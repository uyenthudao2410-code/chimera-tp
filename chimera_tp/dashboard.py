"""24/7 CHIMERA-HYPER v6.0 APEX-SYNERGY HyperOS Daemon, Tunnel & Web Cockpit."""

from __future__ import annotations

import base64
from collections import deque
import gc
import gzip
import hashlib
import http.client
import http.server
import json
import os
import socket
import sys
import threading
from contextlib import ExitStack, contextmanager
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import __version__
from .active_pipe import (
    ActiveQueryServer,
    ComputePlan,
    remote_active_query,
)
from .autopilot import (
    VALID_PROFILES,
    OpsConfig,
    TelemetryStore,
    _build_incremental_sample,
    _http_get_json,
    _http_post_json,
    default_ops_dir,
    format_cluster_markdown_report,
    get_zero_weight_status,
    prepare_merkle_demo_workspace,
    run_daily_autopilot,
)
from .code_search import CodeSearchIndex
from .drop_portal import DropPortalStore, pack_ai_context
from .listener_activation import http_listener, service_reader_thread, verify_all_claimed
from .native import v12_native_caps, v9_native_caps


from .edge_proxy import EdgeGateway, LocalEdgeProxy, edge_fetch_remote as edge_fetch_remote
from .fabric import BeamServer, beam_send
from .ghost_fs import GhostFsEngine
from .http_transport import direct_opener, stream_proxy_reply
from .ghost_pty import GhostPtyManager
from .host_governor import HostYieldGovernor
from .overmind_cortex import OvermindCortex
from .trinity_bridge import TrinityCommandBridge
from .holo_backup import (
    create_holo_backup,
    list_holo_backups,
    restore_holo_backup,
    sanitize_backup_id,
    store_received_shard,
)
from .hyper_wire import HedgedRpcServer, ImmortalMultiPathReceiver, ImmortalMultiPathSender
from .medic import MedicEngine
from .merkle_sync import (
    ShadowMerkleIndex,
    diff_manifests,
    merkle_beam_sync,
    sanitize_workspace_id,
)
from .nat_buster import NatPunchResponder, attempt_direct_punch, discover_nat_profile
from .native import cpu_caps
from .phantom_tunnel import PhantomTunnelClient, PhantomTunnelServer
from .platform import PlatformSubstrate
from .sentinel import SentinelEngine
from .telepathy import DomainDictionary, TelepathicStore, train_domain_dictionary
from .warp import WarpServer


# Phantom-Demand Lazy Loader: keeps cold v6-v12 lab modules out of RAM until explicitly invoked!
_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "build_kolmogorov_packed_html": (".universe_ui", "build_kolmogorov_packed_html"),
    "compact_dashboard_template": (".universe_ui", "compact_dashboard_template"),
    "probe_environment": (".probe", "probe_environment"),
    "ChimeraReceiver": (".protocol", "ChimeraReceiver"),
    "ChimeraSender": (".protocol", "ChimeraSender"),
    "FaultProfile": (".protocol", "FaultProfile"),
    "ApexSynergyEngine": (".apex_synergy", "ApexSynergyEngine"),
    "run_omega_benchmark": (".omega_bench", "run_omega_benchmark"),
    "NeuralPpmCodec": (".omega_compute", "NeuralPpmCodec"),
    "RemoteRamStore": (".omega_compute", "RemoteRamStore"),
    "WasmActivePipe": (".omega_compute", "WasmActivePipe"),
    "build_wasm_byte_counter_module": (".omega_compute", "build_wasm_byte_counter_module"),
    "RegeneratingMeshVault": (".omega_storage", "RegeneratingMeshVault"),
    "SlepianWolfSync": (".omega_storage", "SlepianWolfSync"),
    "detect_fs_mount_caps": (".omega_storage", "detect_fs_mount_caps"),
    "GeneticWireEngine": (".omega_transport", "GeneticWireEngine"),
    "detect_os_tun_caps": (".omega_transport", "detect_os_tun_caps"),
    "AirGapFountainBridge": (".singularity_airgap_crypto", "AirGapFountainBridge"),
    "PlausibleDeniabilityVault": (".singularity_airgap_crypto", "PlausibleDeniabilityVault"),
    "PrivateInfoRetrievalEngine": (".singularity_airgap_crypto", "PrivateInfoRetrievalEngine"),
    "build_deterministic_pir_db": (".singularity_airgap_crypto", "build_deterministic_pir_db"),
    "run_singularity_benchmark": (".singularity_bench", "run_singularity_benchmark"),
    "KolmogorovGrammarCodec": (".singularity_kolmogorov_swarm", "KolmogorovGrammarCodec"),
    "SwarmAnycastMesh": (".singularity_kolmogorov_swarm", "SwarmAnycastMesh"),
    "MerkleCrdtShadowTwin": (".singularity_time_crdt", "MerkleCrdtShadowTwin"),
    "SpeculativeTimeWarpEngine": (".singularity_time_crdt", "SpeculativeTimeWarpEngine"),
    "ProceduralTarpitLabyrinth": (".v10_outlaw_engines", "ProceduralTarpitLabyrinth"),
    "FrostThreshold2of3": (".v10_sovereign_crypto", "FrostThreshold2of3"),
    "WasmLiveTeleportEngine": (".v10_sovereign_runtime", "WasmLiveTeleportEngine"),
    "ActiveMatterCell": (".v11_autopoietic_systems", "ActiveMatterCell"),
    "run_galactic_benchmark": (".v12_bench", "run_galactic_benchmark"),
    "HyperdimensionalVsaMesh": (".v12_galactic_engines", "HyperdimensionalVsaMesh"),
    "LiveClusterIndexer": (".v9_app_index", "LiveClusterIndexer"),
    "RemoteAppStreamEngine": (".v9_app_index", "RemoteAppStreamEngine"),
    "SharedCasTurboCache": (".v9_app_index", "SharedCasTurboCache"),
    "UniversalInstantHub": (".v9_app_index", "UniversalInstantHub"),
    "probe_hw_encoders": (".v9_app_index", "probe_hw_encoders"),
    "run_hyperdrive_benchmark": (".v9_bench", "run_hyperdrive_benchmark"),
    "UnifiedHardwareGrid": (".v9_nvme_grid", "UnifiedHardwareGrid"),
    "VirtualNvmeFabric": (".v9_nvme_grid", "VirtualNvmeFabric"),
    "WorkspaceHandOffManager": (".v9_nvme_grid", "WorkspaceHandOffManager"),
    "execute_whitelisted_kernel": (".v9_nvme_grid", "execute_whitelisted_kernel"),
    "probe_accelerators": (".v9_nvme_grid", "probe_accelerators"),
    "probe_mount_drivers": (".v9_nvme_grid", "probe_mount_drivers"),
}


class _LazyRef:
    """Transparent callable/class proxy importing heavy lab modules strictly on first access."""

    def __init__(self, name: str, mod_rel: str, attr: str) -> None:
        self._name = name
        self._mod_rel = mod_rel
        self._attr = attr
        self._target: Any = None

    def _resolve(self) -> Any:
        if self._target is None:
            import importlib

            mod = importlib.import_module(self._mod_rel, package=__package__)
            self._target = getattr(mod, self._attr)
            globals()[self._name] = self._target
        return self._target

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._resolve()(*args, **kwargs)

    def __getattr__(self, item: str) -> Any:
        return getattr(self._resolve(), item)


for _lname, (_lmod, _lattr) in _LAZY_EXPORTS.items():
    globals()[_lname] = _LazyRef(_lname, _lmod, _lattr)


if TYPE_CHECKING:
    from .apex_synergy import (
        ApexSynergyEngine as ApexSynergyEngine,
    )
    from .omega_bench import (
        run_omega_benchmark as run_omega_benchmark,
    )
    from .omega_compute import (
        NeuralPpmCodec as NeuralPpmCodec,
        RemoteRamStore as RemoteRamStore,
        WasmActivePipe as WasmActivePipe,
        build_wasm_byte_counter_module as build_wasm_byte_counter_module,
    )
    from .omega_storage import (
        RegeneratingMeshVault as RegeneratingMeshVault,
        SlepianWolfSync as SlepianWolfSync,
        detect_fs_mount_caps as detect_fs_mount_caps,
    )
    from .omega_transport import (
        GeneticWireEngine as GeneticWireEngine,
        detect_os_tun_caps as detect_os_tun_caps,
    )
    from .singularity_airgap_crypto import (
        AirGapFountainBridge as AirGapFountainBridge,
        PlausibleDeniabilityVault as PlausibleDeniabilityVault,
        PrivateInfoRetrievalEngine as PrivateInfoRetrievalEngine,
        build_deterministic_pir_db as build_deterministic_pir_db,
    )
    from .singularity_bench import (
        run_singularity_benchmark as run_singularity_benchmark,
    )
    from .singularity_kolmogorov_swarm import (
        KolmogorovGrammarCodec as KolmogorovGrammarCodec,
        SwarmAnycastMesh as SwarmAnycastMesh,
    )
    from .singularity_time_crdt import (
        MerkleCrdtShadowTwin as MerkleCrdtShadowTwin,
        SpeculativeTimeWarpEngine as SpeculativeTimeWarpEngine,
    )
    from .v10_outlaw_engines import (
        ProceduralTarpitLabyrinth as ProceduralTarpitLabyrinth,
    )
    from .v10_sovereign_crypto import (
        FrostThreshold2of3 as FrostThreshold2of3,
    )
    from .v10_sovereign_runtime import (
        WasmLiveTeleportEngine as WasmLiveTeleportEngine,
    )
    from .v11_autopoietic_systems import (
        ActiveMatterCell as ActiveMatterCell,
    )
    from .v12_bench import (
        run_galactic_benchmark as run_galactic_benchmark,
    )
    from .v12_galactic_engines import (
        HyperdimensionalVsaMesh as HyperdimensionalVsaMesh,
    )
    from .v9_app_index import (
        LiveClusterIndexer as LiveClusterIndexer,
        RemoteAppStreamEngine as RemoteAppStreamEngine,
        SharedCasTurboCache as SharedCasTurboCache,
        UniversalInstantHub as UniversalInstantHub,
        probe_hw_encoders as probe_hw_encoders,
    )
    from .v9_bench import (
        run_hyperdrive_benchmark as run_hyperdrive_benchmark,
    )
    from .v9_nvme_grid import (
        UnifiedHardwareGrid as UnifiedHardwareGrid,
        VirtualNvmeFabric as VirtualNvmeFabric,
        WorkspaceHandOffManager as WorkspaceHandOffManager,
        execute_whitelisted_kernel as execute_whitelisted_kernel,
        probe_accelerators as probe_accelerators,
        probe_mount_drivers as probe_mount_drivers,
    )
    from .universe_ui import (
        build_kolmogorov_packed_html as build_kolmogorov_packed_html,
        compact_dashboard_template as compact_dashboard_template,
    )
    from .probe import (
        probe_environment as probe_environment,
    )
    from .protocol import (
        ChimeraReceiver as ChimeraReceiver,
        ChimeraSender as ChimeraSender,
        FaultProfile as FaultProfile,
    )
    from .http_handoff import ManagedHttpListeners


class _PeerKeepAlivePool:
    """Thread-safe HTTP/1.1 Keep-Alive + TCP_NODELAY pool for sub-10ms remote frame & input forwarding."""

    def __init__(self, max_per_host: int = 16, idle_ttl_s: float = 45.0) -> None:
        self._lock = threading.Lock()
        self._max = max(1, int(max_per_host))
        self._idle_ttl_s = max(0.0, float(idle_ttl_s))
        self._conns: dict[tuple[str, str, int], list[tuple[http.client.HTTPConnection, float]]] = {}
        self._peer_cache: dict[str, tuple[float, list[str], str, bool]] = {}

    def resolve_peer_route(self, mm: Any, peer_name: str, *, force: bool = False) -> tuple[list[str], str, bool] | None:
        key = peer_name.lower()
        now = time.monotonic()
        if not force:
            with self._lock:
                cached = self._peer_cache.get(key)
                if cached and (now - cached[0]) < 15.0:
                    return cached[1], cached[2], cached[3]
        st_m = mm.status()
        peers_list = list(st_m.get("peers") or [])
        peer_cfg = None
        for p in peers_list:
            if str(p.get("name") or "").lower() == key:
                peer_cfg = p
                break
        if not peer_cfg:
            return None
        direct_eps = list(peer_cfg.get("endpoints") or [])
        via_hub = False
        eps = list(direct_eps)
        if not direct_eps and str(st_m.get("role") or "").lower() != "hub":
            # Spoke peer without direct endpoints (e.g. win-desktop behind reverse tunnel on svhome): relay via Hub!
            for hp in peers_list:
                if str(hp.get("role") or "").lower() == "hub" and str(hp.get("name") or "").lower() != key:
                    for hep in hp.get("endpoints") or []:
                        if hep and hep not in eps:
                            eps.append(hep)
            if eps:
                via_hub = True
        if not via_hub:
            if peer_cfg.get("lan_ip"):
                ep_l = f"http://{peer_cfg['lan_ip']}:9780"
                if ep_l not in eps:
                    has_loopback = any(
                        (urllib.parse.urlparse(str(e)).hostname or "").lower() in ("127.0.0.1", "localhost", "::1")
                        for e in eps
                    )
                    if has_loopback:
                        eps.append(ep_l)
                    else:
                        eps.insert(0, ep_l)
            if peer_cfg.get("tailscale_ip"):
                ep_t = f"http://{peer_cfg['tailscale_ip']}:9780"
                if ep_t not in eps:
                    eps.append(ep_t)
        sec = mm.get_peer_secret() or ""
        with self._lock:
            self._peer_cache[key] = (now, eps, sec, via_hub)
        return eps, sec, via_hub

    def resolve_peer(self, mm: Any, peer_name: str, *, force: bool = False) -> tuple[list[str], str] | None:
        r = self.resolve_peer_route(mm, peer_name, force=force)
        if not r:
            return None
        return r[0], r[1]

    def invalidate_peer(self, peer_name: str) -> None:
        with self._lock:
            self._peer_cache.pop(peer_name.lower(), None)

    def _checkout(self, scheme: str, host: str, port: int, timeout_s: float) -> tuple[http.client.HTTPConnection, bool]:
        hkey = (scheme, host, port)
        now = time.monotonic()
        expired: list[http.client.HTTPConnection] = []
        chosen: http.client.HTTPConnection | None = None
        with self._lock:
            bucket = self._conns.get(hkey)
            while bucket:
                conn, idle_since = bucket.pop()
                if conn.sock is None or (now - idle_since) > self._idle_ttl_s:
                    expired.append(conn)
                    continue
                chosen = conn
                break
            if bucket is not None and not bucket:
                self._conns.pop(hkey, None)
        for dead in expired:
            try:
                dead.close()
            except Exception:
                pass
        if chosen is not None:
            chosen.timeout = timeout_s
            if chosen.sock is not None:
                try:
                    chosen.sock.settimeout(timeout_s)
                except Exception:
                    pass
            return chosen, True
        if scheme == "https":
            return http.client.HTTPSConnection(host, port, timeout=timeout_s), False
        return http.client.HTTPConnection(host, port, timeout=timeout_s), False

    def _checkin(self, scheme: str, host: str, port: int, conn: http.client.HTTPConnection) -> None:
        if conn.sock is None:
            try:
                conn.close()
            except Exception:
                pass
            return
        hkey = (scheme, host, port)
        now = time.monotonic()
        to_close: list[http.client.HTTPConnection] = []
        with self._lock:
            bucket = self._conns.setdefault(hkey, [])
            live: list[tuple[http.client.HTTPConnection, float]] = []
            for old_conn, idle_since in bucket:
                if old_conn.sock is None or (now - idle_since) > self._idle_ttl_s:
                    to_close.append(old_conn)
                else:
                    live.append((old_conn, idle_since))
            if len(live) < self._max:
                live.append((conn, now))
            else:
                to_close.append(conn)
            if live:
                self._conns[hkey] = live
            else:
                self._conns.pop(hkey, None)
        for dead in to_close:
            try:
                dead.close()
            except Exception:
                pass

    def request(
        self,
        endpoint: str,
        method: str,
        path_qs: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout_s: float = 5.0,
    ) -> tuple[int, dict[str, str], bytes]:
        u = urllib.parse.urlparse(endpoint)
        scheme = (u.scheme or "http").lower()
        host = u.hostname or "127.0.0.1"
        port = u.port or (443 if scheme == "https" else 80)
        hdrs = {"Connection": "keep-alive"}
        if headers:
            hdrs.update(headers)
        if body is not None:
            hdrs.setdefault("Content-Length", str(len(body)))

        stale_errors = (
            http.client.RemoteDisconnected,
            http.client.BadStatusLine,
            BrokenPipeError,
            ConnectionAbortedError,
            ConnectionResetError,
        )
        last_exc: Exception | None = None
        for attempt in range(2):
            conn, reused = self._checkout(scheme, host, port, timeout_s)
            try:
                if conn.sock is None:
                    conn.connect()
                    if conn.sock is not None:
                        try:
                            conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        except Exception:
                            pass
                conn.request(method, path_qs, body=body, headers=hdrs)
                resp = conn.getresponse()
                resp_body = resp.read()
                resp_hdrs = {k: v for k, v in resp.getheaders()}
                status = int(resp.status)
                if resp.will_close:
                    try:
                        conn.close()
                    except Exception:
                        pass
                else:
                    self._checkin(scheme, host, port, conn)
                return status, resp_hdrs, resp_body
            except Exception as exc:
                last_exc = exc
                try:
                    conn.close()
                except Exception:
                    pass
                if attempt == 0 and (reused or method.upper() in ("GET", "HEAD")) and isinstance(exc, stale_errors):
                    continue
                break
        raise RuntimeError(str(last_exc or "peer_request_failed"))


_REMOTE_KEEPALIVE_POOL = _PeerKeepAlivePool(max_per_host=16, idle_ttl_s=45.0)


_GATEWAY_REQUESTS = frozenset((
    "/v1/openai/v1/models",
    "/v1/openai/v1/chat/completions",
    "/v1/openai/v1/responses",
    "/v1/openai/v1/completions",
))


class _ControlHandler(http.server.BaseHTTPRequestHandler):
    """Count work only between successful header parsing and handler return.

    Connection lifetime includes idle keep-alive time and partial reads. Never
    keep a header, query, arbitrary path, request object or client address in
    the aggregate counters.
    """

    def handle_one_request(self) -> None:
        self._active_route = None
        try:
            super().handle_one_request()
        finally:
            if self._active_route is not None:
                self.server.request_finished(self._active_route)
                self._active_route = None

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        if isinstance(self.server, _ThreadingControlServer):
            self._active_route = self.server.request_started(urllib.parse.urlparse(self.path).path)
            if self._active_route is None:
                # Refuse before reading a large prompt, even on a reused socket.
                self.close_connection = True
                self.server.reject_busy(self.request, "gateway_capacity")
                return False
        return True


def _collect_route_consts(value: Any, paths: set[str]) -> None:
    if isinstance(value, str):
        if (
            value.startswith(("/api/", "/v1/", "/remote/"))
            and len(value) <= 96
            and value.isascii()
            and "?" not in value
            and " " not in value
        ):
            paths.add(value)
    elif isinstance(value, (tuple, frozenset)):
        for item in value:
            _collect_route_consts(item, paths)


def _control_routes(handler) -> dict[str, str]:
    # Retain the canonical literals from the router, never client strings.
    # No eager import of the optional substrate for a minimal HTTP server.
    paths = {"/api/health", "/api/status", "/api/pulse", "/mcp", "/.well-known/chimera.json"}
    paths.update(_GATEWAY_REQUESTS)
    module = sys.modules.get(__package__ + ".platform.substrate")
    substrate = getattr(module, "PlatformSubstrate", None)
    for owner, names in ((handler, ("do_GET", "do_POST")), (substrate, ("handle_get", "handle_post"))):
        for name in names:
            code = getattr(getattr(owner, name, None), "__code__", None)
            for value in getattr(code, "co_consts", ()):
                _collect_route_consts(value, paths)
    return {name: name for name in paths}


class _ThreadingControlServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64
    max_connections = 64
    max_gateway_requests = 6

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._inflight_lock = threading.Lock()
        self._inflight_cv = threading.Condition(self._inflight_lock)
        self._inflight = 0
        self._draining = False
        self.client_resets_suppressed = 0
        self.draining_rejects = 0
        self.unhandled_errors = 0
        self._requests = self._active = self._max_active = 0
        self._max_inflight = self._gateway_active = self._gateway_peak = 0
        self._connection_rejects = self._gateway_rejects = 0
        self._busy: dict[str, int] = {}
        self._traffic: dict[str, int] = {}
        super().__init__(*args, **kwargs)
        self._routes = _control_routes(self.RequestHandlerClass)

    def request_started(self, path: str) -> str | None:
        label = self._routes.get(path, "other")
        with self._inflight_lock:
            self._requests += 1
            if label in _GATEWAY_REQUESTS:
                if self._gateway_active >= self.max_gateway_requests:
                    self._gateway_rejects += 1
                    return None
                self._gateway_active += 1
                self._gateway_peak = max(self._gateway_peak, self._gateway_active)
            self._active += 1
            self._max_active = max(self._max_active, self._active)
            self._busy[label] = self._busy.get(label, 0) + 1
            self._traffic[label] = self._traffic.get(label, 0) + 1
        return label

    def request_finished(self, label: str) -> None:
        with self._inflight_lock:
            if label in _GATEWAY_REQUESTS:
                self._gateway_active -= 1
            self._active -= 1
            self._busy[label] -= 1
            if not self._busy[label]:
                del self._busy[label]

    def begin_drain(self) -> None:
        with self._inflight_cv:
            self._draining = True
            self._inflight_cv.notify_all()

    def wait_drain(self, timeout_s: float = 2.5) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        with self._inflight_cv:
            while self._inflight > 0:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                self._inflight_cv.wait(timeout=rem)
            return True

    def shield_stats(self) -> dict[str, Any]:
        with self._inflight_lock:
            top = sorted(self._traffic.items(), key=lambda pair: -pair[1])[:10]
            return {
                "requests": self._requests,
                "active": self._active,
                "max_active": self._max_active,
                "busy": dict(self._busy),
                "top": dict(top),
                "client_resets_suppressed": int(self.client_resets_suppressed),
                "draining_rejects": int(self.draining_rejects),
                "unhandled_errors": int(self.unhandled_errors),
                "inflight": int(self._inflight),
                "max_inflight": self._max_inflight,
                "connection_limit": self.max_connections,
                "connection_rejects": self._connection_rejects,
                "gateway_active": self._gateway_active,
                "gateway_peak": self._gateway_peak,
                "gateway_limit": self.max_gateway_requests,
                "gateway_rejects": self._gateway_rejects,
                "draining": bool(self._draining),
            }

    @staticmethod
    def reject_busy(request: Any, reason: str) -> None:
        body = json.dumps({"ok": False, "error": reason}).encode("ascii")
        try:
            # The accept loop must never wait on a slow reader.
            request.setblocking(False)
            request.sendall(
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Type: application/json\r\n"
                b"Retry-After: 1\r\n"
                b"Content-Length: %d\r\n"
                b"Connection: close\r\n\r\n" % len(body) + body
            )
        except OSError:
            pass

    def process_request(self, request: Any, client_address: Any) -> None:
        # ThreadingMixIn starts the thread in process_request. Reserve here so
        # a burst cannot create unbounded threads or slip past wait_drain().
        reason = ""
        with self._inflight_cv:
            if self._draining:
                self.draining_rejects += 1
                reason = "daemon_draining"
            elif self._inflight >= self.max_connections:
                self._connection_rejects += 1
                reason = "connection_capacity"
            else:
                self._inflight += 1
                self._max_inflight = max(self._max_inflight, self._inflight)
        if reason:
            self.reject_busy(request, reason)
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._release_connection()
            raise

    def _release_connection(self) -> None:
        with self._inflight_cv:
            self._inflight -= 1
            if not self._inflight:
                self._inflight_cv.notify_all()

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release_connection()

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)):
            with self._inflight_lock:
                self.client_resets_suppressed += 1
            return
        if isinstance(exc, OSError):
            err_no = getattr(exc, "errno", None)
            win_err = getattr(exc, "winerror", None)
            if err_no in (32, 103, 104, 10053, 10054) or win_err in (64, 995, 10053, 10054):
                with self._inflight_lock:
                    self.client_resets_suppressed += 1
                return
        if isinstance(exc, RuntimeError) and "substrate_closed" in str(exc) and self._draining:
            with self._inflight_lock:
                self.draining_rejects += 1
            return
        with self._inflight_lock:
            self.unhandled_errors += 1
        super().handle_error(request, client_address)


class _VsaServiceOnDemand:
    """Share one VSA database connection across consumers only after a VSA operation."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()
        self._service = None
        self._closed = False

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        with self._lock:
            if self._closed:
                raise RuntimeError("vsa_service_closed")
            if self._service is None:
                from .vsa_memory_service import SharedVsaMemoryService
                self._service = SharedVsaMemoryService(db_path=self._path)
            return getattr(self._service, name)

    def close(self):
        with self._lock:
            self._closed = True
            if self._service is not None:
                self._service.close()
                self._service = None


class ChimeraDaemon:
    """24/7 Zero-Weight Mission-Control HTTP + UDP service host & daily self-scheduling daemon."""

    def __init__(
        self,
        config: OpsConfig | None = None,
        ops_dir: Path | None = None,
        auto_seed_on_empty: bool = False,
    ) -> None:
        self.ops_dir = Path(ops_dir) if ops_dir else default_ops_dir()
        self.config = config if config is not None else OpsConfig.load(self.ops_dir)
        self.store = TelemetryStore(self.ops_dir / "telemetry.db")
        self.telepathy_store = TelepathicStore(self.ops_dir / "dicts")
        self.merkle_root = self.ops_dir / "merkle_workspaces"
        self.merkle_root.mkdir(parents=True, exist_ok=True)
        self.backup_root = self.ops_dir / "holo_backups"
        self.backup_root.mkdir(parents=True, exist_ok=True)
        self.auto_seed_on_empty = auto_seed_on_empty

        self.nat_responder = NatPunchResponder()
        self.edge_gateway = EdgeGateway(
            targets=self.config.edge_targets, telepathy_store=self.telepathy_store
        )
        self.sentinel = SentinelEngine(ops_dir=self.ops_dir)
        self.code_search = CodeSearchIndex(self.ops_dir / "code_index.db")

        fs_root = (
            Path(self.config.search_roots[0])
            if self.config.search_roots
            else (
                Path(self.config.allowed_query_roots[0])
                if self.config.allowed_query_roots
                else self.ops_dir
            )
        )
        self.ghost_pty = GhostPtyManager()
        self.ghost_fs = GhostFsEngine(fs_root)
        self.medic = MedicEngine(self.ops_dir)
        self.vsa_memory = _VsaServiceOnDemand(self.ops_dir / "vsa_memory.db")
        self.drop_portal = DropPortalStore(
            self.ops_dir / "drop_portal",
            default_ttl_s=int(getattr(self.config, "drop_ttl_s", 600)),
        )
        self._synergy: Any = None
        self._remote_ram: Any = None
        self._genetic_wire: Any = None
        self._time_warp: Any = None
        self._pir_lock = threading.Lock()
        self._pir_slab: bytes | None = None
        self._v9_lock = threading.Lock()
        self._v9_nvme: VirtualNvmeFabric | None = None
        self._v9_indexer: LiveClusterIndexer | None = None
        self._v9_cas: SharedCasTurboCache | None = None
        self._v9_hub: UniversalInstantHub | None = None
        self._v9_handoff: WorkspaceHandOffManager | None = None

        self._run_lock = threading.Lock()
        self._scheduler_lock = threading.Lock()
        self._ephemeral_mode = int(self.config.beam_port) == 0 and int(self.config.query_port) == 0
        self._status_cache_lock = threading.Lock()
        self._status_refresh: threading.Event | None = None
        self._status_gzip_lock = threading.Lock()
        self._status_gzip_data: bytes | None = None
        self._status_cache_ts: float = 0.0
        self._status_cache_data: tuple[dict[str, Any], bytes, str] | None = None
        self._last_nat_result: dict[str, Any] | None = None
        self._flow_lock = threading.Lock()
        self.host_governor = HostYieldGovernor(role=self.config.role)
        self.overmind = OvermindCortex(ops_dir=self.ops_dir, node_id=self.config.node_name)
        self.overmind.midbrain.vsa_memory = self.vsa_memory
        _cfg_peer_radar = str(getattr(self.config, "peer_radar_url", "") or "").strip()
        _peer_ip_s = str(self.config.peer_ipv4 or "").strip()
        _peer_ip_parts = _peer_ip_s.split(".")
        _is_tailscale_peer = (
            len(_peer_ip_parts) == 4
            and all(p.isdigit() for p in _peer_ip_parts)
            and int(_peer_ip_parts[0]) == 100
            and 64 <= int(_peer_ip_parts[1]) <= 127
        )
        # Over Tailscale, peer :8787 is typically Tailscale Serve HTTPS; peer_trinity_resolver
        # already retrieves radar telemetry cleanly via Chimera :9780/api/trinity/status without
        # triggering TLS handshake errors every 10s.
        _peer_radar = (
            _cfg_peer_radar
            if _cfg_peer_radar
            else (
                f"http://{_peer_ip_s}:8787"
                if self.config.role == "controller" and _peer_ip_s and not _is_tailscale_peer
                else ""
            )
        )
        self.trinity = TrinityCommandBridge(
            governor=self.host_governor,
            tquota_admin_url=str(getattr(self.config, "tquota_admin_url", "http://127.0.0.1:12504")),
            radar_url=str(getattr(self.config, "radar_url", "http://127.0.0.1:8787")),
            peer_radar_url=_peer_radar,
            peer_trinity_resolver=(self.active_edge_peer_base if self.config.role == "controller" else None),
            ephemeral_mode=self._ephemeral_mode,
            on_flow=self.record_flow,
            overmind=self.overmind,
        )
        self._flow_seq: int = 0
        self._flow_ring: deque[dict[str, Any]] = deque(maxlen=28)
        self._peer_health_lock = threading.Lock()
        self._peer_health_ts: float = 0.0
        self._peer_health_busy: bool = False
        self._peer_health_cache: dict[str, Any] | None = None
        self._stop = threading.Event()
        self._beam_srv: BeamServer | None = None
        self._rpc_srv: HedgedRpcServer | None = None
        self._query_srv: ActiveQueryServer | None = None
        self._immortal_rx: ImmortalMultiPathReceiver | None = None
        self._warp_srv: WarpServer | None = None
        self._local_edge_proxy: LocalEdgeProxy | None = None
        self._phantom_srv: PhantomTunnelServer | None = None
        self._phantom_client: PhantomTunnelClient | None = None
        self._httpd: _ThreadingControlServer | None = None
        self._http_acceptor: ManagedHttpListeners | None = None
        self._threads: list[threading.Thread] = []
        self.http_addr: tuple[str, int] = ("127.0.0.1", 0)
        self.platform = PlatformSubstrate(self)
        self._omega_spine_lock = threading.Lock()
        self._omega_spine: Any = None
        self._catalog_requests = 0

    def _mcp_post(self, raw: bytes, headers: Any) -> tuple[int, Any, dict[str, str]]:
        """A stateless tools/list probe needs neither sessions nor a process sweeper."""
        if self._omega_spine is None and len(raw) <= 4096 and b"tools/list" in raw:
            with self._omega_spine_lock:
                if self._omega_spine is None:
                    from .omega_spine.mcp_catalog import stateless_listing

                    reply = stateless_listing(raw, headers)
                    if reply is not None:
                        self._catalog_requests += 1
                        return 200, reply, {}
        return self.omega_spine.mcp.handle_post(raw, headers)

    def _install_omega_spine(self, runtime: Any) -> None:
        """Publish under the same lock as discovery and hot reload, after initialization."""
        if not self._ephemeral_mode:
            runtime.iron_cage.start_sweeper(interval_s=4.0)
        if self._catalog_requests:
            runtime.mcp.record_catalog_requests(self._catalog_requests)
            self._catalog_requests = 0
        self._omega_spine = runtime

    @property
    def omega_spine(self) -> Any:
        if self._omega_spine is None:
            with self._omega_spine_lock:
                if self._omega_spine is None:
                    from .omega_spine.runtime import OmegaSpineRuntime

                    runtime = OmegaSpineRuntime(
                        ops_dir=self.ops_dir,
                        ephemeral=self._ephemeral_mode,
                        on_activity=self.platform.evidence.activity_observer(
                            self.config.node_name, synthetic=self._ephemeral_mode
                        ),
                    )
                    self._install_omega_spine(runtime)
        return self._omega_spine

    def hot_reload_omega_spine(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Zero-Downtime Cryo Hot-Graft Reload: AST-verify, freeze 5h Quota/Hive state, reload & swap."""
        import ast as _ast
        import importlib as _importlib

        t0 = time.perf_counter()
        spine_dir = Path(__file__).resolve().parent / "omega_spine"
        target_mods = (
            "quota_shield",
            "contract_gate",
            "serial_coroner",
            "phoenix_reincarnation",
            "godmode",
            "polyglot_impact",
            "polyglot_verify",
            "agent_cycle",
            "mcp_catalog",
            "streamable_mcp",
            "runtime",
            "hook_router",
        )
        # Step 1 (Law 6 Safety Gate): Verify every module parses cleanly BEFORE touching live runtime!
        syntax_errs: list[dict[str, Any]] = []
        verified_files: list[str] = []
        for mname in target_mods:
            fp = spine_dir / f"{mname}.py"
            if not fp.is_file():
                continue
            try:
                _ast.parse(fp.read_text(encoding="utf-8", errors="replace"), filename=str(fp))
                verified_files.append(fp.name)
            except SyntaxError as exc:
                syntax_errs.append({"file": fp.name, "line": int(exc.lineno or 0), "message": str(exc.msg)})
        if syntax_errs:
            return {
                "ok": False,
                "stage": "ast_preflight",
                "syntax_errors": syntax_errs,
                "swapped": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "verified_files": verified_files,
                "swapped": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        with self._omega_spine_lock:
            old_rt = self._omega_spine
            quota_cryo: dict[str, Any] | None = None
            saved_leases: list[dict[str, Any]] = []
            saved_sessions: dict[str, str] = {}
            if old_rt is not None:
                try:
                    quota_cryo = old_rt.quota_shield.export_cryo_state()
                except Exception:
                    quota_cryo = None
                try:
                    saved_leases = list(old_rt.hive.list_leases() or [])
                except Exception:
                    saved_leases = []
                try:
                    with old_rt.sessions._lock:
                        for scid, sinfo in old_rt.sessions._sessions.items():
                            ws_v = str(sinfo.get("workspace") or "").strip()
                            if ws_v:
                                saved_sessions[scid] = ws_v
                except Exception:
                    saved_sessions = {}

            reloaded: list[str] = []
            pkg_prefix = f"{__package__}.omega_spine"
            for mname in target_mods:
                fq = f"{pkg_prefix}.{mname}"
                if fq in sys.modules:
                    _importlib.reload(sys.modules[fq])
                    reloaded.append(mname)

            hr_mod = _importlib.import_module(f"{pkg_prefix}.runtime")
            new_rt = hr_mod.OmegaSpineRuntime(
                ops_dir=self.ops_dir,
                ephemeral=self._ephemeral_mode,
                on_activity=self.platform.evidence.activity_observer(
                    self.config.node_name, synthetic=self._ephemeral_mode
                ),
            )
            thaw_res: dict[str, Any] = {}
            if quota_cryo is not None:
                try:
                    thaw_res = new_rt.quota_shield.import_cryo_state(quota_cryo)
                except Exception:
                    thaw_res = {}
            for scid, ws_v in saved_sessions.items():
                try:
                    new_rt.sessions.register(scid, ws_v)
                except Exception:
                    pass
            leases_restored = 0
            for ls in saved_leases:
                try:
                    if ls.get("repo") and ls.get("agent_id"):
                        new_rt.hive.acquire_lease(
                            agent_id=str(ls["agent_id"]),
                            repo=str(ls["repo"]),
                            files=list(ls.get("files") or []),
                            intent=str(ls.get("intent") or "cryo_graft"),
                            ttl_s=max(30.0, float(ls.get("remaining_s") or 120.0)),
                            hard_lock=bool(ls.get("hard_lock", False)),
                        )
                        leases_restored += 1
                except Exception:
                    pass
            self._install_omega_spine(new_rt)

        if old_rt is not None:
            try:
                old_rt.close()
            except Exception:
                pass

        return {
            "ok": True,
            "swapped": True,
            "reloaded_modules": reloaded,
            "verified_files": verified_files,
            "quota_thaw": thaw_res,
            "sessions_restored": len(saved_sessions),
            "leases_restored": leases_restored,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    @property
    def synergy(self) -> Any:
        if self._synergy is None:
            self._synergy = ApexSynergyEngine(
                ops_dir=self.ops_dir,
                allowed_roots=self._allowed_roots(),
                tquota_admin_url=str(getattr(self.config, "tquota_admin_url", "http://127.0.0.1:12504")),
                tquota_relay_url=str(getattr(self.config, "tquota_relay_url", "http://127.0.0.1:12500")),
                radar_url=str(getattr(self.config, "radar_url", "http://127.0.0.1:8787")),
                radar_root=str(getattr(self.config, "radar_root", "")),
                tquota_data_dir=str(getattr(self.config, "tquota_data_dir", "")),
            )
        return self._synergy

    @property
    def remote_ram(self) -> Any:
        if self._remote_ram is None:
            self._remote_ram = RemoteRamStore(max_bytes=16 * 1024 * 1024)
        return self._remote_ram

    @property
    def genetic_wire(self) -> Any:
        if self._genetic_wire is None:
            self._genetic_wire = GeneticWireEngine()
        return self._genetic_wire

    @property
    def time_warp(self) -> Any:
        if self._time_warp is None:
            self._time_warp = SpeculativeTimeWarpEngine()
        return self._time_warp

    def record_flow(
        self,
        lane: str,
        src: str,
        dst: str,
        op: str,
        wire_bytes: int = 0,
        elapsed_ms: float = 0.0,
        detail: str = "",
        ok: bool = True,
    ) -> dict[str, Any]:
        with self._flow_lock:
            self._flow_seq += 1
            ev = {
                "id": self._flow_seq,
                "ts": datetime.now().astimezone().strftime("%H:%M:%S"),
                "lane": lane,
                "src": src,
                "dst": dst,
                "op": op,
                "bytes": int(wire_bytes),
                "ms": round(float(elapsed_ms), 2),
                "detail": detail[:140],
                "ok": bool(ok),
            }
            self._flow_ring.append(ev)
        genesis = getattr(getattr(self, "platform", None), "_genesis", None)
        if genesis is not None:
            genesis.evolution.observe(str(op) + ":" + detail[:140], ms=max(0, ev["ms"]),
                                      bytes_out=max(0, ev["bytes"]), error=detail[:140] if not ok else "")
        return ev

    def list_flows(self, limit: int = 16) -> list[dict[str, Any]]:
        with self._flow_lock:
            items = list(self._flow_ring)
        return list(reversed(items[-max(1, limit) :]))

    def get_cached_peer_health(self) -> dict[str, Any] | None:
        if self.config.role != "controller" or self._ephemeral_mode or not self.config.peer_ipv4:
            return None
        now = time.monotonic()
        with self._peer_health_lock:
            cached = self._peer_health_cache
            need_refresh = (now - self._peer_health_ts) > 4.0 and not self._peer_health_busy
            if need_refresh:
                self._peer_health_busy = True

        if need_refresh:
            def _probe_peer() -> None:
                res: dict[str, Any]
                try:
                    t0 = time.perf_counter()
                    base = self.active_edge_peer_base()
                    with urllib.request.urlopen(f"{base}/api/health", timeout=1.2) as r:
                        data = json.loads(r.read().decode("utf-8"))
                    res = {
                        "online": True,
                        "node_name": data.get("node_name", self.config.peer_name or "svhome"),
                        "version": data.get("version"),
                        "hardware": data.get("hardware", {}),
                        "native_v9": data.get("native_v9", {}),
                        "native_v12": data.get("native_v12", {}),
                        "zero_weight": data.get("zero_weight", {}),
                        "probe_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    }
                except Exception as exc:
                    res = {"online": False, "node_name": self.config.peer_name or "svhome", "error": str(exc)[:80]}
                with self._peer_health_lock:
                    self._peer_health_cache = res
                    self._peer_health_ts = time.monotonic()
                    self._peer_health_busy = False

            threading.Thread(target=_probe_peer, daemon=True, name="chimera-peer-probe").start()
        return cached

    def active_edge_peer_base(self) -> str:
        if self._phantom_client is not None:
            st = self._phantom_client.status()
            if st.get("connected") and st.get("mode") == "PHANTOM_5MS_DIRECT":
                loc_p = (st.get("listeners") or {}).get(int(self.config.peer_dashboard_port))
                if loc_p:
                    return f"http://127.0.0.1:{loc_p}"
        if self._phantom_srv is not None:
            st = self._phantom_srv.stats()
            rev_p = (st.get("reverse_listeners") or {}).get(int(self.config.peer_dashboard_port or 9780))
            if rev_p and any(bool(s.get("punched")) for s in (st.get("sessions") or [])):
                return f"http://127.0.0.1:{rev_p}"
        return self.peer_http_base()

    def _should_proxy(self, is_local_flag: bool = False) -> bool:
        return (
            not is_local_flag
            and self.config.role == "controller"
            and bool(self.config.peer_ipv4)
        )

    def search_stats(self, *, local_only: bool = False) -> dict[str, Any]:
        """Report the current index, with at most one hop to an indexing peer."""
        stats = self.code_search.stats()
        if local_only or stats.get("indexed_files") or not self.config.peer_ipv4:
            return stats
        # Two fresh peers with empty indexes must not relay back to each other.
        url = f"{self.peer_http_base()}/api/search/stats?local=1"
        deadline = time.monotonic() + 4.0
        for attempt in range(2):
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                return _http_get_json(url, timeout_s=remaining)
            except urllib.error.HTTPError:
                break
            except (OSError, http.client.HTTPException):
                if attempt == 0 and time.monotonic() + 0.25 < deadline:
                    time.sleep(0.25)
                    continue
                break
            except ValueError:
                break
        return {**stats, "source": "local", "fallback": "peer_unavailable"}

    def authenticate_peer_request(self, req: urllib.request.Request) -> None:
        """Attach the node credential only to an exact configured peer origin."""
        if self.config.peer_ipv4:
            from .platform.peer_guard import authenticate_peer_request

            authenticate_peer_request(req, self.peer_http_base())

    def proxy_request(
        self,
        method: str,
        path_and_query: str,
        body_bytes: bytes | None = None,
        timeout_s: float = 12.0,
    ) -> tuple[int, str, bytes]:
        bases: list[str] = []
        act = self.active_edge_peer_base()
        if act != self.peer_http_base():
            bases.append(act)
        bases.append(self.peer_http_base())
        last_exc: Exception | None = None
        for b in bases:
            url = f"{b}{path_and_query}"
            headers = {"Content-Type": "application/json"} if method == "POST" else {}
            req = urllib.request.Request(url, data=body_bytes if method == "POST" else None, headers=headers, method=method)
            self.authenticate_peer_request(req)
            t0 = time.perf_counter()
            try:
                opener = direct_opener()
                with opener.open(req, timeout=timeout_s) as r:
                    rb = r.read()
                    sc = int(r.status)
                    ms = (time.perf_counter() - t0) * 1000.0
                    p_clean = path_and_query.split("?", 1)[0]
                    lane = "tarpit" if "/tarpit" in p_clean else "phantom"
                    self.record_flow(
                        lane,
                        self.config.node_name,
                        self.config.peer_name or "svhome",
                        p_clean,
                        wire_bytes=len(rb) + len(body_bytes or b""),
                        elapsed_ms=ms,
                        detail=f"HTTP {sc} via {'PH5M' if b != self.peer_http_base() else 'DIRECT'}",
                        ok=sc < 400,
                    )
                    return sc, str(r.headers.get("Content-Type", "application/json")), rb
            except urllib.error.HTTPError as he:
                return int(he.code), str(he.headers.get("Content-Type", "application/json")), he.read()
            except Exception as exc:
                last_exc = exc
        raise RuntimeError(f"Peer proxy unreachable: {last_exc}")

    def _allowed_roots(self) -> list[Path]:
        roots = [Path(p).resolve() for p in self.config.allowed_query_roots]
        roots.append(self.ops_dir.resolve())
        if self.config.watched_query_file and self.config.watched_query_file != "@synthetic":
            roots.append(Path(self.config.watched_query_file).resolve().parent)
        for p in self.config.search_roots:
            roots.append(Path(p).resolve())
        for p in self.config.backup_targets:
            roots.append(Path(p).resolve())
        return roots

    def _assert_path_allowed(self, raw_path: str) -> Path:
        cand = Path(raw_path).resolve()
        allowed = self._allowed_roots()
        if not any(cand == r or r in cand.parents for r in allowed):
            raise PermissionError(f"Path outside allowed roots: {cand}")
        return cand

    def peer_http_base(self) -> str:
        if self.config.peer_ipv4:
            return f"http://{self.config.peer_ipv4}:{self.config.peer_dashboard_port}"
        return f"http://127.0.0.1:{self.http_addr[1]}"

    def _get_v9_nvme(self) -> VirtualNvmeFabric:
        with self._v9_lock:
            if self._v9_nvme is None:
                self._v9_nvme = VirtualNvmeFabric(root=self.ghost_fs.root_dir, max_cache_bytes=4 * 1024 * 1024)
            return self._v9_nvme

    def _get_v9_indexer(self) -> LiveClusterIndexer:
        with self._v9_lock:
            if self._v9_indexer is None:
                if (
                    not self.config.search_roots
                    and not self.config.allowed_query_roots
                    and self.ghost_fs.root_dir == Path.home()
                ):
                    roots = [Path(__file__).resolve().parents[1]]
                else:
                    roots = [self.ghost_fs.root_dir]
                    repo_cand = self.ghost_fs.root_dir / "chimera-tp"
                    if repo_cand.is_dir():
                        roots.insert(0, repo_cand)
                    else:
                        for p in self._allowed_roots():
                            if p not in roots:
                                roots.append(p)
                self._v9_indexer = LiveClusterIndexer(roots=roots[:4], max_corpus_bytes=1536 * 1024)
                self._v9_indexer.build_index(max_files=200)
            return self._v9_indexer

    def _get_v9_cas(self) -> SharedCasTurboCache:
        with self._v9_lock:
            if self._v9_cas is None:
                self._v9_cas = SharedCasTurboCache(max_bytes=4 * 1024 * 1024)
            return self._v9_cas

    def _get_v9_hub(self) -> UniversalInstantHub:
        with self._v9_lock:
            if self._v9_hub is None:
                self._v9_hub = UniversalInstantHub(max_items=64)
            return self._v9_hub

    def _get_v9_handoff(self) -> WorkspaceHandOffManager:
        with self._v9_lock:
            if self._v9_handoff is None:
                self._v9_handoff = WorkspaceHandOffManager(max_tasks=64)
            return self._v9_handoff

    def start(self, *, standby_http: bool = False, phantom_readers=None,
              resume_phantom=None) -> "ChimeraDaemon":
        """Start services, optionally holding an inherited HTTP anchor for a local manager."""
        if phantom_readers is None:
            if resume_phantom is not None:
                raise ValueError("restoring a PHANTOM session requires a reader ownership barrier")
            return self._start_services(standby_http, None, None)
        if not (standby_http and self.config.role == "server"):
            raise ValueError("managed PHANTOM readers require server-mode socket activation")
        from .listener_activation import ServiceReaderStartup

        startup = ServiceReaderStartup()
        with startup.during_construction(), phantom_readers.freeze():
            try:
                return self._start_services(standby_http, phantom_readers, resume_phantom, startup=startup)
            except BaseException:
                # Let waiting threads exit without reading from the supervisor's sockets.
                startup.decide(False)
                phantom_readers.retire()
                raise

    def _start_services(self, standby_http, phantom_readers, resume_phantom, *, startup=None) -> "ChimeraDaemon":
        host_b, port_b = self.config.dashboard_bind.rsplit(":", 1)
        if standby_http:
            managed = (sys.platform.startswith("linux") and os.environ.get("LISTEN_PID") == str(os.getpid())
                       and os.environ.get("LISTEN_FDS") and 0 < int(port_b) <= 65535)
            if not managed:
                raise ValueError("HTTP standby requires service-manager activation on a fixed port")
        ephemeral_mode = int(self.config.beam_port) == 0 and int(self.config.query_port) == 0

        # 1) Start persistent BeamServer (supporting kind=3 Merkle patches)
        self._beam_srv = BeamServer(
            bind_ip="0.0.0.0",
            bind_port=int(self.config.beam_port),
            vault_dir=self.ops_dir / "rx_vault",
            out_dir=self.ops_dir / "received_beam",
            merkle_root=self.merkle_root,
        ).start()
        self.config.beam_port = self._beam_srv.ctrl_addr[1]

        # 2) Start Dual-Stack HedgedRpcServer (IPv4 + optional IPv6)
        rpc_binds: list[tuple[str, int]] = [("0.0.0.0", int(self.config.rpc_v4_port))]
        if int(self.config.rpc_v6_port) >= 0:
            try:
                self._rpc_srv = HedgedRpcServer(
                    rpc_binds + [("::", int(self.config.rpc_v6_port))],
                    handler=lambda b: b"CHIMERA-PONG:" + b[:32],
                ).start()
            except OSError:
                self._rpc_srv = HedgedRpcServer(
                    rpc_binds, handler=lambda b: b"CHIMERA-PONG:" + b[:32]
                ).start()
        else:
            self._rpc_srv = HedgedRpcServer(
                rpc_binds, handler=lambda b: b"CHIMERA-PONG:" + b[:32]
            ).start()
        self.config.rpc_v4_port = self._rpc_srv.addrs[0][1]
        if len(self._rpc_srv.addrs) > 1:
            self.config.rpc_v6_port = self._rpc_srv.addrs[1][1]

        # 3) Start ActiveQueryServer (AQ01/AQ02 + Fluid Compute + Telepathy)
        self._query_srv = ActiveQueryServer(
            bind_ip="0.0.0.0",
            bind_port=int(self.config.query_port),
            allowed_roots=self._allowed_roots(),
            telepathy_store=self.telepathy_store,
        ).start()
        self.config.query_port = self._query_srv.addr[1]

        # 4) Start ImmortalMultiPathReceiver (IPv4 + optional IPv6)
        imm_v4_p = 0 if ephemeral_mode else int(self.config.immortal_v4_port)
        imm_v6_p = 0 if ephemeral_mode else int(self.config.immortal_v6_port)
        if imm_v4_p >= 0:
            imm_binds = [("0.0.0.0", imm_v4_p)]
            if imm_v6_p >= 0:
                try:
                    self._immortal_rx = ImmortalMultiPathReceiver(
                        imm_binds + [("::", imm_v6_p)]
                    ).start()
                except OSError:
                    self._immortal_rx = ImmortalMultiPathReceiver(imm_binds).start()
            else:
                self._immortal_rx = ImmortalMultiPathReceiver(imm_binds).start()
            self.config.immortal_v4_port = self._immortal_rx.addrs[0][1]
            if len(self._immortal_rx.addrs) > 1:
                self.config.immortal_v6_port = self._immortal_rx.addrs[1][1]

            def _drain_immortal() -> None:
                while not self._stop.is_set() and self._immortal_rx is not None:
                    try:
                        self._immortal_rx.wait_any_stats(timeout_s=0.3)
                    except TimeoutError:
                        continue
                    except Exception:
                        break

            th_imm = service_reader_thread(_drain_immortal)
            th_imm.start()
            self._threads.append(th_imm)

        # 5) Start HTTP Control Cockpit
        daemon_ref = self
        host_b = host_b.strip("[]") or "127.0.0.1"

        class Handler(_ControlHandler):
            protocol_version = "HTTP/1.1"
            timeout = 15.0

            # StreamRequestHandler sets TCP_NODELAY after binding self.connection.
            disable_nagle_algorithm = True

            def _accepts_gzip(self) -> bool:
                encodings = (self.headers.get("Accept-Encoding") or "").lower()
                for part in encodings.split(","):
                    name, *params = part.split(";")
                    if name.strip() != "gzip":
                        continue
                    for param in params:
                        key, _, value = param.partition("=")
                        if key.strip() == "q":
                            try:
                                return 0 < float(value) <= 1
                            except ValueError:
                                return False
                    return True
                return False

            def _send_bytes(
                self,
                code: int,
                ctype: str,
                raw: bytes,
                extra_headers: dict[str, str] | None = None,
                *,
                gzip_encoded: bool = False,
            ) -> None:
                ct_low = (ctype or "").lower()
                already_compressed = ct_low.startswith(
                    ("image/", "video/", "audio/", "multipart/", "application/octet-stream")
                )
                use_gzip = gzip_encoded or (
                    not already_compressed and len(raw) >= 512 and self._accepts_gzip()
                )
                body = gzip.compress(raw, compresslevel=5) if use_gzip and not gzip_encoded else raw
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Vary", "Accept-Encoding")
                if use_gzip:
                    self.send_header("Content-Encoding", "gzip")
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                try:
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    self.close_connection = True

            def _send_json(
                self,
                code: int,
                obj: Any,
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self._send_bytes(
                    code,
                    "application/json; charset=utf-8",
                    body,
                    extra_headers=extra_headers,
                )

            def _send_shard(self, path: Path) -> None:
                import zlib

                try:
                    stream = path.open("rb")
                except FileNotFoundError:
                    self._send_json(404, {"error": "Shard not found"})
                    return
                with stream:
                    remaining = os.fstat(stream.fileno()).st_size
                    # Use identity framing for HTTP/1.0 clients that cannot dechunk.
                    accepted = self.headers.get("Accept-Encoding", "").lower().split(",")
                    compress = (remaining >= 512 and self.request_version == "HTTP/1.1"
                                and any(token.strip() == "gzip" for token in accepted))
                    encoder = zlib.compressobj(level=5, wbits=31) if compress else None
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Vary", "Accept-Encoding")
                    if encoder is None:
                        self.send_header("Content-Length", str(remaining))
                    else:
                        self.send_header("Content-Encoding", "gzip")
                        self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    try:
                        while remaining:
                            block = stream.read(min(remaining, 64 * 1024))
                            if not block:
                                self.close_connection = True
                                return
                            remaining -= len(block)
                            if encoder is None:
                                self.wfile.write(block)
                            else:
                                self._write_http_chunk(encoder.compress(block))
                        if encoder is not None:
                            self._write_http_chunk(encoder.flush())
                            self.wfile.write(b"0\r\n\r\n")
                    except OSError:
                        self.close_connection = True

            def _write_http_chunk(self, block: bytes) -> None:
                if block:
                    self.wfile.write(f"{len(block):x}\r\n".encode("ascii"))
                    self.wfile.write(block)
                    self.wfile.write(b"\r\n")

            def _read_body(self) -> bytes:
                clen = int(self.headers.get("Content-Length", "0"))
                max_b = max(1024 * 1024, int(os.environ.get("CHIMERA_MAX_HTTP_BODY_BYTES", str(32 * 1024 * 1024))))
                if clen > max_b:
                    self.close_connection = True
                    raise ValueError(f"http_body_too_large:{clen}>{max_b}")
                return self.rfile.read(clen) if clen > 0 else b""

            def _allow_management_request(self) -> bool:
                path = urllib.parse.urlsplit(self.path).path
                if path.startswith("/v1/genesis/") or path == "/v1/intent/submit":
                    from .platform.genesis import Rejected
                    from .platform.genesis.http import admit
                    try:
                        admit(self.command, path, self.headers, self.client_address[0],
                              daemon_ref.platform.mycelium.mode)
                        return True
                    except (ValueError, TypeError) as exc:
                        self.close_connection = True
                        self._send_json(exc.status if isinstance(exc, Rejected) else 400,
                                        {"ok": False, "error": str(exc)}, {"Connection": "close"})
                        return False
                if self.client_address[0] in ("127.0.0.1", "::1"):
                    return True
                from .platform.peer_guard import load_peer_secret, verify_peer_auth

                # Remote health checks must not grant access to the virtual-host proxy.
                path = urllib.parse.urlsplit(self.path).path
                host = (self.headers.get("Host") or "").lower().partition(":")[0].rstrip(".")
                if (self.command == "GET" and path in ("/api/health", "/.well-known/chimera.json")
                        and not host.endswith(".chimera.local")):
                    return True
                secret = load_peer_secret()
                if secret and verify_peer_auth(self.headers.get("X-Chimera-Peer-Auth"), expected=secret):
                    if path != "/api/phantom/offer" and not path.startswith(("/v1/topology/", "/v1/hyperion/", "/v1/omega/cas/", "/v1/harness/", "/v1/memory/", "/v1/exorcist/", "/v1/apex/", "/v1/retrieval/", "/v1/ssd/", "/v1/autopoiesis/", "/v1/tquota/", "/v1/agy/", "/v1/turbo/", "/v1/autonomy/", "/v1/exoskeleton/")):
                        del self.headers["X-Chimera-Peer-Auth"]
                    return True
                # A denied POST can still have an unread body on this connection.
                self.close_connection = True
                self._send_json(403, {"error": "peer_auth_required"}, {"Connection": "close"})
                return False

            def _proxy_virtual_host(self) -> bool:
                hostname = str(self.headers.get("Host") or "").strip().lower().partition(":")[0]
                if not hostname.endswith(".chimera.local"):
                    return False
                result = daemon_ref.platform.handle_host_proxy(
                    self.command, self.path, self.headers,
                    self._read_body() if self.command == "POST" else b"",
                    response_writer=lambda upstream: stream_proxy_reply(
                        self, upstream, accepts_gzip=self._accepts_gzip(),
                    ),
                )
                if result is None:
                    return False
                if result is not True:
                    self._send_bytes(*result)
                return True

            def do_GET(self) -> None:
                if not self._allow_management_request() or self._proxy_virtual_host():
                    return
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/mcp":
                    code, obj, hdrs = daemon_ref.omega_spine.mcp.handle_get(self.headers)
                    self._send_json(code, obj, extra_headers=hdrs)
                    return
                if parsed.path == "/v1/hook/status":
                    self._send_json(200, daemon_ref.omega_spine.hooks.status())
                    return
                if parsed.path == "/v1/omega/cage":
                    self._send_json(200, daemon_ref.omega_spine.iron_cage.status())
                    return
                if parsed.path == "/v1/omega/tournament":
                    self._send_json(200, daemon_ref.omega_spine.tournament.status())
                    return
                if parsed.path == "/v1/omega/release/status":
                    self._send_json(200, daemon_ref.omega_spine.release_conductor.status())
                    return
                if parsed.path == "/v1/omega/release/units":
                    self._send_json(200, daemon_ref.omega_spine.release_conductor.render_os_watcher_units())
                    return
                if parsed.path == "/v1/omega/blockers":
                    qs = urllib.parse.parse_qs(parsed.query)
                    repo_q = (qs.get("repo") or [""])[0].strip() or None
                    alerts = daemon_ref.omega_spine.hooks.list_blocker_alerts(repo=repo_q)
                    self._send_json(200, {"ok": True, "count": len(alerts), "alerts": alerts})
                    return
                if parsed.path == "/v1/omega/hygiene":
                    from .omega_spine.release_conductor import context_hygiene_audit

                    qs = urllib.parse.parse_qs(parsed.query)
                    repo_q = (qs.get("repo") or [""])[0].strip()
                    self._send_json(200, context_hygiene_audit([repo_q] if repo_q else []))
                    return
                if parsed.path == "/v1/omega/precog":
                    qs = urllib.parse.parse_qs(parsed.query)
                    cid = (qs.get("conversation_id") or [""])[0].strip()
                    repo_q = (qs.get("repo") or [""])[0].strip() or None
                    st_p = daemon_ref.omega_spine.precog.status()
                    if cid:
                        st_p["conversation_id"] = cid
                        st_p["has_blocking_errors"] = daemon_ref.omega_spine.precog.has_blocking_errors(cid, repo_q)
                        st_p["blocking_errors"] = daemon_ref.omega_spine.precog.get_blocking_errors(cid, repo_q)
                    self._send_json(200, st_p)
                    return
                if parsed.path == "/v1/omega/watch-progress":
                    from .omega_spine.hook_router import watch_progress_until_change

                    qs = urllib.parse.parse_qs(parsed.query)
                    path_q = (qs.get("path") or [""])[0].strip()
                    cwd_q = (qs.get("cwd") or [""])[0].strip() or daemon_ref.omega_spine.sessions.get_workspace() or os.getcwd()
                    try:
                        wait_s = max(0.1, min(300.0, float((qs.get("wait_s") or ["60"])[0])))
                    except ValueError:
                        wait_s = 60.0
                    try:
                        min_delta = max(1, min(100000, int((qs.get("min_delta") or ["25"])[0])))
                    except ValueError:
                        min_delta = 25
                    stop_ev = getattr(daemon_ref, "_stop_event", None)
                    res_w = watch_progress_until_change(
                        cwd_q,
                        path_q,
                        wait_s=wait_s,
                        min_delta=min_delta,
                        stop_event=stop_ev if isinstance(stop_ev, threading.Event) else None,
                    )
                    self._send_json(200, res_w)
                    return
                if parsed.path == "/v1/omega/overdrive/status":
                    from .omega_spine.codex_overdrive import get_codex_overdrive
                    self._send_json(200, get_codex_overdrive().status())
                    return
                if parsed.path == "/v1/omega/sentinel/status":
                    from .omega_spine.sentinel_mesh import get_sentinel_mesh_store
                    self._send_json(200, get_sentinel_mesh_store().status())
                    return
                if parsed.path == "/v1/omega/phoenix/status":
                    from .omega_spine.phoenix_reincarnation import get_phoenix_engine
                    phx = get_phoenix_engine()
                    qs = urllib.parse.parse_qs(parsed.query)
                    repo_q = (qs.get("repo") or [""])[0].strip()
                    cid_q = (qs.get("cid") or qs.get("conversation_id") or [""])[0].strip()
                    st_phx = phx.status(repo=repo_q)
                    if cid_q:
                        q_sess = daemon_ref.omega_spine.quota_shield.status(cid=cid_q).get("session") or {}
                        st_phx["viscosity"] = phx.compute_viscosity(
                            cid=cid_q,
                            est_traj_chars=int(q_sess.get("est_traj_chars") or 0),
                            tool_calls=int(q_sess.get("tool_calls") or 0),
                            invocations=int(q_sess.get("invocations") or 0),
                        )
                    self._send_json(200, st_phx)
                    return
                if parsed.path == "/v1/omega/phoenix/search":
                    from .omega_spine.phoenix_reincarnation import get_phoenix_engine
                    qs = urllib.parse.parse_qs(parsed.query)
                    q_txt = (qs.get("query") or qs.get("q") or [""])[0].strip()
                    lin_q = (qs.get("lineage_id") or [""])[0].strip()
                    repo_q = (qs.get("repo") or [""])[0].strip()
                    lim_q = int((qs.get("limit") or ["5"])[0] or 5)
                    self._send_json(200, get_phoenix_engine().lineage_search(q_txt, lineage_id=lin_q, repo=repo_q, limit=lim_q))
                    return
                if parsed.path == "/v1/omega/mnemosyne/status":
                    mn = daemon_ref.omega_spine.mnemosyne
                    if mn is None:
                        self._send_json(503, {"ok": False, "error": "mnemosyne_cortex_unavailable"})
                    else:
                        self._send_json(200, mn.status())
                    return
                if parsed.path == "/v1/omega/mnemosyne/genesis":
                    mn = daemon_ref.omega_spine.mnemosyne
                    if mn is None:
                        self._send_json(503, {"ok": False, "error": "mnemosyne_cortex_unavailable"})
                    else:
                        qs = urllib.parse.parse_qs(parsed.query)
                        repo_q = (qs.get("repo") or [""])[0].strip()
                        try:
                            max_chars = max(128, min(16000, int((qs.get("max_chars") or ["2400"])[0])))
                        except ValueError:
                            max_chars = 2400
                        self._send_json(200, mn.build_genesis_capsule(repo_q, max_chars=max_chars))
                    return
                if parsed.path == "/v1/omega/guard/status":
                    gd = daemon_ref.omega_spine.guard
                    if gd is None:
                        self._send_json(503, {"ok": False, "error": "guard_evolver_unavailable"})
                    else:
                        self._send_json(200, gd.status())
                    return
                if parsed.path == "/v1/omega/exocortex/status":
                    self._send_json(200, daemon_ref.omega_spine.exocortex_status())
                    return
                if parsed.path == "/v1/omega/synapse/status":
                    qs = urllib.parse.parse_qs(parsed.query)
                    admin_u = (qs.get("tquota_admin_url") or [""])[0].strip() or None
                    self._send_json(200, daemon_ref.omega_spine.hyper_synapse.thermal_status(tquota_admin_url=admin_u))
                    return
                if parsed.path == "/v1/omega/prometheus/status":
                    self._send_json(200, daemon_ref.omega_spine.prometheus_zero.status())
                    return
                if parsed.path == "/v1/omega/singularity/status":
                    self._send_json(200, daemon_ref.omega_spine.singularity_zero.status())
                    return
                if parsed.path == "/v1/omega/singularity/reflex":
                    qs = urllib.parse.parse_qs(parsed.query)
                    repo_arg = (qs.get("repo") or [""])[0].strip() or daemon_ref.omega_spine.sessions.get_workspace() or ""
                    self._send_json(200, daemon_ref.omega_spine.singularity_zero.reflex_audit(repo_arg))
                    return
                if parsed.path == "/v1/omega/darwin/status":
                    self._send_json(200, daemon_ref.omega_spine.darwin.status())
                    return
                if parsed.path == "/v1/omega/quota/status":
                    qs = urllib.parse.parse_qs(parsed.query)
                    cid_q = (qs.get("cid") or qs.get("conversation_id") or [""])[0].strip() or None
                    self._send_json(200, daemon_ref.omega_spine.quota_shield.status(cid=cid_q))
                    return
                if parsed.path == "/v1/omega/quota/hygiene":
                    qs = urllib.parse.parse_qs(parsed.query)
                    repo_q = (qs.get("repo") or [""])[0].strip() or daemon_ref.omega_spine.sessions.get_workspace() or ""
                    self._send_json(
                        200,
                        daemon_ref.omega_spine.quota_shield.prompt_hygiene_report([repo_q] if repo_q else []),
                    )
                    return
                if parsed.path == "/v1/omega/quota/seismograph":
                    self._send_json(200, daemon_ref.omega_spine.quota_shield.harness_seismograph())
                    return
                if parsed.path == "/v1/omega/quota/audit-batching":
                    qs = urllib.parse.parse_qs(parsed.query)
                    b_dir = (qs.get("brain_dir") or [""])[0].strip() or None
                    lim_q = max(1, min(100, int((qs.get("limit") or ["20"])[0] or 20)))
                    from .omega_spine.serial_coroner import audit_brain_dir

                    self._send_json(200, audit_brain_dir(brain_dir=b_dir, limit=lim_q))
                    return
                if parsed.path == "/v1/omega/quota/psychic-trailer":
                    self._send_json(200, daemon_ref.omega_spine.hooks.psychic_trailer_stats())
                    return
                if parsed.path == "/v1/omega/quota/hook-atp":
                    qs = urllib.parse.parse_qs(parsed.query)
                    b_dir = (qs.get("brain_dir") or [""])[0].strip() or None
                    lim_q = max(1, min(100, int((qs.get("limit") or ["20"])[0] or 20)))
                    from .omega_spine.serial_coroner import audit_hook_atp

                    self._send_json(200, audit_hook_atp(brain_dir=b_dir, limit=lim_q))
                    return
                if parsed.path == "/v1/omega/sovereignty/status":
                    self._send_json(200, daemon_ref.omega_spine.quota_shield.oauth_sovereignty_audit())
                    return
                if parsed.path == "/v1/omega/blackboard":
                    qs = urllib.parse.parse_qs(parsed.query)
                    repo_q = (qs.get("repo") or [""])[0].strip()
                    topic_q = (qs.get("topic") or [""])[0].strip()
                    excl_q = (qs.get("exclude_agent") or [""])[0].strip()
                    since_q = int((qs.get("since_seq") or ["0"])[0] or 0)
                    lim_q = int((qs.get("limit") or ["16"])[0] or 16)
                    self._send_json(
                        200,
                        daemon_ref.omega_spine.quota_shield.blackboard_read(
                            repo=repo_q,
                            topic=topic_q,
                            exclude_agent=excl_q,
                            since_seq=since_q,
                            limit=lim_q,
                        ),
                    )
                    return
                if parsed.path == "/v1/omega/status":
                    plat_res = daemon_ref.platform.handle_get(parsed, self.headers, client_ip=self.client_address[0])
                    base_obj = dict(plat_res[1]) if (plat_res is not None and isinstance(plat_res[1], dict)) else {"ok": True}
                    base_obj["omega_spine"] = daemon_ref.omega_spine.status()
                    self._send_json(plat_res[0] if plat_res is not None else 200, base_obj)
                    return
                if parsed.path in ("/v1/bios/spore", "/v1/bios/stream"):
                    raw_fn = getattr(daemon_ref.platform, "handle_bios_get_stream", None)
                    if callable(raw_fn) and raw_fn(self, parsed, self.headers):
                        return
                if parsed.path == "/.well-known/chimera.json" or parsed.path.startswith("/v1/"):
                    try:
                        plat_res = daemon_ref.platform.handle_get(parsed, self.headers, client_ip=self.client_address[0])
                    except RuntimeError as exc:
                        if "substrate_closed" in str(exc):
                            self._send_json(503, {"ok": False, "error": "daemon_draining"})
                            return
                        raise
                    if plat_res is not None:
                        self._send_json(plat_res[0], plat_res[1])
                        return
                if parsed.path in ("/remote", "/remote/"):
                    from .platform.remote_assets import remote_page

                    mm = daemon_ref.platform.mycelium
                    st_m = mm.status()
                    peers_raw = list(st_m.get("peers") or [])
                    peers_m = [str(p.get("name") or "") for p in peers_raw if p.get("name")]
                    local_nm = str(st_m.get("node_name") or "svhome").strip()
                    if local_nm and not any(p.lower() == local_nm.lower() for p in peers_m):
                        peers_m.append(local_nm)
                    default_peer = "DaoChienThang" if any(p.lower() == "daochienthang" for p in peers_m) else (peers_m[0] if peers_m else local_nm)
                    hub_ip = str(st_m.get("tailscale_ip") or "").strip() if st_m.get("role") == "hub" else ""
                    if not hub_ip:
                        for p in peers_raw:
                            if str(p.get("role") or "") == "hub" and p.get("tailscale_ip"):
                                hub_ip = str(p["tailscale_ip"]).strip()
                                break
                    ts_ip = hub_ip or "100.116.112.22"
                    rdp_map: dict[str, str] = {default_peer: f"{ts_ip}:33890"}
                    for p in peers_raw:
                        pn = str(p.get("name") or "").strip()
                        if not pn:
                            continue
                        if pn.lower() == "daochienthang":
                            rdp_map[pn] = f"{ts_ip}:33890"
                        elif p.get("tailscale_ip"):
                            rdp_map[pn] = f"{str(p['tailscale_ip']).strip()}:3389"
                    if local_nm:
                        local_ts = str(st_m.get("tailscale_ip") or ts_ip).strip()
                        rdp_map.setdefault(local_nm, f"{local_ts}:3389")
                    compressed = self._accepts_gzip()
                    html_bytes = remote_page(
                        compressed=compressed,
                        default_peer=default_peer,
                        rdp_target=rdp_map.get(default_peer, f"{ts_ip}:33890"),
                        rdp_targets=rdp_map,
                        ssh_target=f"{ts_ip}:2222",
                        hub_name=local_nm,
                        peers=peers_m or [default_peer],
                    )
                    self._send_bytes(
                        200,
                        "text/html; charset=utf-8",
                        html_bytes,
                        extra_headers={"Cache-Control": "no-cache"},
                        gzip_encoded=compressed,
                    )
                    return
                if parsed.path == "/remote/manifest.webmanifest":
                    from .platform.remote_assets import render_manifest_json

                    self._send_bytes(
                        200,
                        "application/manifest+json; charset=utf-8",
                        render_manifest_json(),
                        extra_headers={"Cache-Control": "public, max-age=3600"},
                    )
                    return
                if parsed.path == "/remote/apple-touch-icon.png":
                    from .platform.remote_assets import render_apple_touch_icon_png

                    self._send_bytes(
                        200,
                        "image/png",
                        render_apple_touch_icon_png(),
                        extra_headers={"Cache-Control": "public, max-age=86400"},
                    )
                    return
                if parsed.path == "/remote/icon.svg":
                    from .platform.remote_assets import render_icon_svg

                    self._send_bytes(
                        200,
                        "image/svg+xml; charset=utf-8",
                        render_icon_svg(),
                        extra_headers={"Cache-Control": "public, max-age=86400"},
                    )
                    return
                if parsed.path == "/remote/rtc/status":
                    from .platform.rtc_bridge import rtc_status

                    self._send_json(200, rtc_status())
                    return
                if parsed.path == "/remote/rdp":
                    qs_rdp = urllib.parse.parse_qs(parsed.query)
                    peer_r = (qs_rdp.get("peer") or [""])[0].strip()
                    addr_r = (qs_rdp.get("addr") or [""])[0].strip()
                    if not addr_r:
                        mm = daemon_ref.platform.mycelium
                        st_m = mm.status()
                        hub_ip = str(st_m.get("tailscale_ip") or "").strip() if st_m.get("role") == "hub" else ""
                        for p in (st_m.get("peers") or []):
                            if str(p.get("role") or "") == "hub" and p.get("tailscale_ip"):
                                hub_ip = str(p["tailscale_ip"]).strip()
                                break
                        ts_ip = hub_ip or "100.116.112.22"
                        if peer_r.lower() == "daochienthang":
                            addr_r = f"{ts_ip}:33890"
                        else:
                            for p in (st_m.get("peers") or []):
                                if str(p.get("name") or "").lower() == peer_r.lower() and p.get("tailscale_ip"):
                                    addr_r = f"{str(p['tailscale_ip']).strip()}:3389"
                                    break
                        if not addr_r:
                            addr_r = f"{str(st_m.get('tailscale_ip') or ts_ip).strip()}:3389"
                    safe_fn = "".join(c if c.isalnum() or c in "-_" else "_" for c in (peer_r or "CHIMERA"))[:40]
                    rdp_body = (
                        f"full address:s:{addr_r}\r\n"
                        "prompt for credentials:i:1\r\n"
                        "screen mode id:i:2\r\n"
                        "smart sizing:i:1\r\n"
                        "compression:i:1\r\n"
                        "audiomode:i:0\r\n"
                        "redirectclipboard:i:1\r\n"
                        "autoreconnection enabled:i:1\r\n"
                    ).encode("utf-8")
                    self._send_bytes(
                        200,
                        "application/x-rdp; charset=utf-8",
                        rdp_body,
                        extra_headers={
                            "Content-Disposition": f'attachment; filename="CHIMERA_{safe_fn}.rdp"',
                            "Cache-Control": "no-store",
                        },
                    )
                    return
                if parsed.path in ("/remote/ws", "/remote/audio-ws"):
                    from .platform.remote_ws import proxy_ws_to_peer, serve_local_audio_ws, serve_local_ws

                    qs = urllib.parse.parse_qs(parsed.query)
                    peer_q = (qs.get("peer") or [""])[0].strip()
                    mm = daemon_ref.platform.mycelium
                    if peer_q and peer_q.lower() != mm.node_name.lower():
                        resolved = _REMOTE_KEEPALIVE_POOL.resolve_peer_route(mm, peer_q)
                        if not resolved:
                            self._send_json(404, {"ok": False, "error": f"unknown_peer:{peer_q}"})
                            return
                        eps, sec, via_hub = resolved
                        fwd_pairs = [(k, v) for k, vals in qs.items() if (via_hub or k != "peer") for v in vals]
                        fwd_q = urllib.parse.urlencode(fwd_pairs)
                        proxy_ws_to_peer(self, eps, sec, fwd_q, ws_path=parsed.path)
                        return
                    if parsed.path == "/remote/audio-ws":
                        serve_local_audio_ws(self, qs)
                    else:
                        serve_local_ws(self, qs)
                    return
                if parsed.path == "/remote/fs/download":
                    from .platform import file_beam as _fb

                    _fb.handle_fs_download(self, daemon_ref, parsed, _REMOTE_KEEPALIVE_POOL)
                    return
                if parsed.path == "/remote/fs/beam/status":
                    from .platform import file_beam as _fb

                    qs_b = urllib.parse.parse_qs(parsed.query)
                    jid = (qs_b.get("id") or [""])[0].strip()
                    res_b = _fb.list_beam_jobs(job_id=jid)
                    self._send_json(200 if res_b.get("ok") else 404, res_b)
                    return
                if parsed.path == "/remote/roi":
                    # Out-of-band Lossless PNG / 4:4:4 Retina Zoom ROI & Crystal 1x Full-Frame Sharpen
                    qs = urllib.parse.parse_qs(parsed.query)
                    peer_q = (qs.get("peer") or [""])[0].strip()
                    allow_full = (qs.get("full") or ["0"])[0].strip() == "1"
                    max_w_q = 2560 if allow_full else 1200
                    max_h_q = 1600 if allow_full else 1200
                    rx = int((qs.get("x") or ["0"])[0] or "0")
                    ry = int((qs.get("y") or ["0"])[0] or "0")
                    rw = max(32, min(max_w_q, int((qs.get("w") or ["640"])[0] or "640")))
                    rh = max(32, min(max_h_q, int((qs.get("h") or ["480"])[0] or "480")))
                    prev_h = int((qs.get("prev") or ["0"])[0] or "0") & 0xFFFFFFFF
                    mm = daemon_ref.platform.mycelium
                    is_remote_peer = bool(peer_q) and peer_q.lower() != mm.node_name.lower()
                    if is_remote_peer:
                        resolved = _REMOTE_KEEPALIVE_POOL.resolve_peer_route(mm, peer_q)
                        if not resolved:
                            self._send_json(404, {"ok": False, "error": f"unknown_peer:{peer_q}"})
                            return
                        eps, sec, via_hub = resolved
                        peer_part = f"peer={urllib.parse.quote(peer_q, safe='')}&" if via_hub else ""
                        fwd_q = f"{peer_part}x={rx}&y={ry}&w={rw}&h={rh}&prev={prev_h}&full={'1' if allow_full else '0'}"
                        last_err = "peer_unreachable"
                        for ep in eps:
                            try:
                                st_u, hdr_u, body_u = _REMOTE_KEEPALIVE_POOL.request(
                                    str(ep).rstrip("/"),
                                    "GET",
                                    f"/remote/roi?{fwd_q}",
                                    headers={"X-Chimera-Peer-Auth": sec} if sec else {},
                                    timeout_s=4.0,
                                )
                                h_low = {k.lower(): v for k, v in hdr_u.items()}
                                xh = {"Cache-Control": "no-store"}
                                for hk in ("X-Chimera-Roi-Box", "X-Chimera-Roi-Hash", "X-Chimera-Roi-Fmt", "X-Chimera-Roi-Fallback"):
                                    hv = h_low.get(hk.lower())
                                    if hv:
                                        xh[hk] = hv
                                if st_u == 204:
                                    self.send_response(204)
                                    for k_h, v_h in xh.items():
                                        self.send_header(k_h, v_h)
                                    self.send_header("Content-Length", "0")
                                    self.end_headers()
                                    return
                                self._send_bytes(st_u, h_low.get("content-type") or "image/png", body_u, extra_headers=xh)
                                return
                            except Exception as exc:
                                last_err = str(exc)
                        _REMOTE_KEEPALIVE_POOL.invalidate_peer(peer_q)
                        self._send_json(502, {"ok": False, "error": f"roi_proxy_failed:{last_err[:120]}"})
                        return
                    if os.name != "nt":
                        self.send_response(204)
                        self.send_header("X-Chimera-Roi-Fallback", "ws")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    from .platform.remote_control import capture_sharp_roi

                    res_roi = capture_sharp_roi(rx, ry, rw, rh, prev_hash=prev_h, quality=95, allow_full=allow_full)
                    if not res_roi:
                        self._send_json(500, {"ok": False, "error": "roi_capture_failed"})
                        return
                    img_b, h_val, ax, ay, aw, ah, fmt_id = res_roi
                    xh = {
                        "Cache-Control": "no-store",
                        "X-Chimera-Roi-Box": f"{ax},{ay},{aw},{ah}",
                        "X-Chimera-Roi-Hash": str(h_val),
                        "X-Chimera-Roi-Fmt": str(fmt_id),
                    }
                    if not img_b:
                        self.send_response(204)
                        for k_h, v_h in xh.items():
                            self.send_header(k_h, v_h)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self._send_bytes(200, "image/png" if fmt_id == 2 else "image/jpeg", img_b, extra_headers=xh)
                    return
                if parsed.path in ("/remote/frame.jpg", "/remote/stream"):
                    qs = urllib.parse.parse_qs(parsed.query)
                    peer_q = (qs.get("peer") or [""])[0].strip()
                    mon_i = int((qs.get("monitor") or ["1"])[0] or "1")
                    w_i = max(320, min(3840, int((qs.get("w") or ["1920"])[0] or "1920")))
                    q_i = max(25, min(95, int((qs.get("q") or ["84"])[0] or "84")))
                    fps_f = max(1.0, min(30.0, float((qs.get("fps") or ["15"])[0] or "15")))
                    draw_cur = (qs.get("cursor") or ["1"])[0].strip() != "0"
                    sub_raw = (qs.get("sub") or [""])[0].strip()
                    sub_opt = int(sub_raw) if sub_raw in ("0", "1", "2") else None
                    prev_sig = (qs.get("prev") or [""])[0].strip()
                    mm = daemon_ref.platform.mycelium
                    is_remote_peer = bool(peer_q) and peer_q.lower() != mm.node_name.lower()

                    if is_remote_peer:
                        resolved = _REMOTE_KEEPALIVE_POOL.resolve_peer(mm, peer_q)
                        if not resolved:
                            self._send_json(404, {"ok": False, "error": f"unknown_peer:{peer_q}"})
                            return
                        eps, sec = resolved
                        fwd_q = f"monitor={mon_i}&w={w_i}&q={q_i}&fps={fps_f}&cursor={'1' if draw_cur else '0'}"
                        if sub_opt is not None:
                            fwd_q += f"&sub={sub_opt}"
                        if prev_sig:
                            fwd_q += f"&prev={urllib.parse.quote(prev_sig, safe='')}"
                        last_err = "peer_unreachable"
                        if parsed.path == "/remote/frame.jpg":
                            for ep in eps:
                                try:
                                    st_u, hdr_u, body_u = _REMOTE_KEEPALIVE_POOL.request(
                                        str(ep).rstrip("/"),
                                        "GET",
                                        f"/remote/frame.jpg?{fwd_q}",
                                        headers={"X-Chimera-Peer-Auth": sec} if sec else {},
                                        timeout_s=6.0,
                                    )
                                    xh = {"Cache-Control": "no-store"}
                                    h_low = {k.lower(): v for k, v in hdr_u.items()}
                                    for hk in ("X-Chimera-Rect", "X-Chimera-Cursor", "X-Chimera-Monitors", "X-Chimera-Capture-Ms", "X-Chimera-Sig"):
                                        hv = h_low.get(hk.lower())
                                        if hv:
                                            xh[hk] = hv
                                    if st_u == 204:
                                        self.send_response(204)
                                        for k_h, v_h in xh.items():
                                            self.send_header(k_h, v_h)
                                        self.send_header("Content-Length", "0")
                                        self.end_headers()
                                        return
                                    ctype_u = h_low.get("content-type") or "image/jpeg"
                                    self._send_bytes(st_u, ctype_u, body_u, extra_headers=xh)
                                    return
                                except Exception as exc:
                                    last_err = str(exc)
                            _REMOTE_KEEPALIVE_POOL.invalidate_peer(peer_q)
                            self._send_json(502, {"ok": False, "error": f"stream_proxy_failed:{last_err[:120]}"})
                            return

                        # Streaming pass-through for /remote/stream (multipart MJPEG)
                        opener = direct_opener()
                        for ep in eps:
                            target_url = f"{str(ep).rstrip('/')}/remote/stream?{fwd_q}"
                            req = urllib.request.Request(
                                target_url,
                                method="GET",
                                headers={"X-Chimera-Peer-Auth": sec} if sec else {},
                            )
                            try:
                                resp_u = opener.open(req, timeout=15.0)
                                try:
                                    self.send_response(200)
                                    self.send_header("Content-Type", resp_u.headers.get("Content-Type") or "multipart/x-mixed-replace; boundary=chimeraframe")
                                    self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                                    self.send_header("Pragma", "no-cache")
                                    self.send_header("X-Accel-Buffering", "no")
                                    self.send_header("Connection", "close")
                                    self.end_headers()
                                    self.close_connection = True
                                    while True:
                                        chunk = resp_u.read(16384)
                                        if not chunk:
                                            break
                                        self.wfile.write(chunk)
                                        self.wfile.flush()
                                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                                    pass
                                finally:
                                    resp_u.close()
                                return
                            except Exception as exc:
                                last_err = str(exc)
                        self._send_json(502, {"ok": False, "error": f"stream_proxy_failed:{last_err[:120]}"})
                        return

                    # Local Windows capture / MJPEG stream
                    from .platform.remote_control import capture_frame_jpeg, iter_mjpeg_frames

                    if parsed.path == "/remote/frame.jpg":
                        try:
                            mime_f, img_b, meta_f = capture_frame_jpeg(
                                monitor=mon_i,
                                max_width=w_i,
                                quality=q_i,
                                draw_cursor=draw_cur,
                                subsampling=sub_opt,
                                prev_sig=prev_sig,
                            )
                            xh_loc = {
                                "Cache-Control": "no-store",
                                "X-Chimera-Rect": str(meta_f["rect"]),
                                "X-Chimera-Cursor": str(meta_f["cursor"]),
                                "X-Chimera-Monitors": str(meta_f["monitors"]),
                                "X-Chimera-Capture-Ms": str(meta_f["capture_ms"]),
                                "X-Chimera-Sig": str(meta_f.get("sig") or ""),
                            }
                            if meta_f.get("unchanged"):
                                self.send_response(204)
                                for k_h, v_h in xh_loc.items():
                                    self.send_header(k_h, v_h)
                                self.send_header("Content-Length", "0")
                                self.end_headers()
                                return
                            self._send_bytes(200, mime_f, img_b, extra_headers=xh_loc)
                        except Exception as exc:
                            self._send_json(500, {"ok": False, "error": str(exc)})
                        return

                    # /remote/stream local MJPEG generator
                    self.send_response(200)
                    self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=chimeraframe")
                    self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                    self.send_header("Pragma", "no-cache")
                    self.send_header("X-Accel-Buffering", "no")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    try:
                        for frame_b in iter_mjpeg_frames(
                            monitor=mon_i, max_width=w_i, quality=q_i, fps=fps_f, draw_cursor=draw_cur
                        ):
                            hdr = (
                                b"--chimeraframe\r\n"
                                b"Content-Type: image/jpeg\r\n"
                                + f"Content-Length: {len(frame_b)}\r\n\r\n".encode("ascii")
                            )
                            self.wfile.write(hdr)
                            self.wfile.write(frame_b)
                            self.wfile.write(b"\r\n")
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        pass
                    return
                if parsed.path == "/":
                    payload, raw_json, etag = daemon_ref.get_cached_status()
                    if "packed=1" in parsed.query:
                        cfg_d = payload.get("config") or {}
                        ph_d = payload.get("phantom") or {}
                        boot_obj = {
                            "version": payload.get("version"),
                            "config": {"node_name": cfg_d.get("node_name"), "role": cfg_d.get("role")},
                            "hardware": payload.get("hardware"),
                            "zero_weight": payload.get("zero_weight"),
                            "phantom": {"client": ph_d.get("client")} if ph_d.get("client") else {},
                            "cluster": {"summary": (payload.get("cluster") or {}).get("summary", {})},
                        }
                        safe_boot = json.dumps(boot_obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
                        packed_raw = build_kolmogorov_packed_html(safe_boot, '""')
                        self._send_bytes(
                            200,
                            "text/html; charset=utf-8",
                            packed_raw,
                            extra_headers={"Cache-Control": "no-cache", "X-Chimera-Packed": "kolmogorov-deflate-raw"},
                        )
                        return
                    init_obj = dict(payload)
                    try:
                        init_obj["platform"] = daemon_ref.platform.pulse_summary()
                    except Exception:
                        pass
                    try:
                        init_obj["flows"] = daemon_ref.list_flows(limit=12)
                    except Exception:
                        pass
                    try:
                        gen_inst = getattr(daemon_ref.platform, "_genesis", None)
                        if gen_inst is not None:
                            init_obj["genesis"] = gen_inst.status()
                    except Exception:
                        pass
                    safe_json = json.dumps(init_obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
                    hydrated = compact_dashboard_template().replace(
                        "/*__INIT_STATE__*/null", safe_json, 1
                    ).replace("/*__INIT_ETAG__*/\"\"", json.dumps(etag), 1)
                    self._send_bytes(
                        200,
                        "text/html; charset=utf-8",
                        hydrated.encode("utf-8"),
                        extra_headers={"Cache-Control": "no-cache"},
                    )
                    return
                if parsed.path == "/api/health":
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "version": __version__,
                            "package_version": __version__,
                            "api_version": "12.0.0",
                            "node_name": daemon_ref.config.node_name,
                            "role": daemon_ref.config.role,
                            "hardware": cpu_caps(),
                            "native_v9": v9_native_caps(),
                            "native_v12": v12_native_caps(),
                            "zero_weight": get_zero_weight_status(),
                        },
                    )
                    return
                if parsed.path == "/api/pulse":
                    _, _, etag = daemon_ref.get_cached_status()
                    sent_st = daemon_ref.sentinel.latest_status() or {}
                    latest_event = daemon_ref.store.latest_event()
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "ts_ms": int(time.time() * 1000),
                            "ts_local": datetime.now().astimezone().strftime("%H:%M:%S"),
                            "zero_weight": get_zero_weight_status(),
                            "phantom": daemon_ref.phantom_status(),
                            "sentinel_status": sent_st.get("status", "PENDING"),
                            "sentinel_services": sent_st.get("services", []),
                            "latest_event": latest_event,
                            "portal_count": len(daemon_ref.drop_portal.list_items()),
                            "pty_sessions": len(daemon_ref.ghost_pty.list_sessions()),
                            "status_etag": etag,
                            "peer": daemon_ref.get_cached_peer_health(),
                            "flows": daemon_ref.list_flows(limit=16),
                            "edge": daemon_ref.edge_stats(),
                            "trinity": daemon_ref.trinity.pulse_summary(),
                            "platform": daemon_ref.platform.pulse_summary(),
                            "http_shield": daemon_ref._httpd.shield_stats() if daemon_ref._httpd is not None else {},
                        },
                        extra_headers={"Cache-Control": "no-store"},
                    )
                    return
                if parsed.path == "/api/galactic/tarpit" or parsed.path.startswith("/api/galactic/tarpit/"):
                    if daemon_ref._should_proxy("local=1" in parsed.query):
                        try:
                            sc, ct, rb = daemon_ref.proxy_request("GET", self.path, timeout_s=8.0)
                            self._send_bytes(sc, ct, rb)
                        except Exception as exc:
                            self._send_json(502, {"error": str(exc)})
                        return
                    rel = parsed.path[len("/api/galactic/tarpit"):] or "/"
                    t0_tp = time.perf_counter()
                    tp_data = ProceduralTarpitLabyrinth().inspect_path(rel)
                    daemon_ref.record_flow(
                        "tarpit",
                        "probe",
                        daemon_ref.config.node_name,
                        "TARPIT_0KB",
                        wire_bytes=len(tp_data.get("content", "") or ""),
                        elapsed_ms=(time.perf_counter() - t0_tp) * 1000.0,
                        detail=f"path={rel} disk=0B",
                        ok=True,
                    )
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "node_name": daemon_ref.config.node_name,
                            "stateless": True,
                            **tp_data,
                        },
                    )
                    return

                if parsed.path == "/api/hyperdrive/search":
                    qs = urllib.parse.parse_qs(parsed.query)
                    q = qs.get("q", [""])[0]
                    limit = max(1, min(50, int(qs.get("limit", ["20"])[0])))
                    local_only = "local=1" in parsed.query
                    res = daemon_ref._get_v9_indexer().search(q, limit=limit)
                    hits = [{"node": daemon_ref.config.node_name, **h} for h in res.get("hits", [])]
                    tot_matches = int(res.get("total_matches", 0))
                    if not local_only and daemon_ref._should_proxy(False):
                        try:
                            pq = f"/api/hyperdrive/search?q={urllib.parse.quote(q)}&limit={limit}&local=1"
                            sc, _, rb = daemon_ref.proxy_request("GET", pq, timeout_s=4.0)
                            if sc == 200:
                                pr = json.loads(rb.decode("utf-8"))
                                p_name = pr.get("node_name", daemon_ref.config.peer_name or "peer")
                                hits.extend({"node": p_name, **h} for h in pr.get("hits", []))
                                tot_matches += int(pr.get("total_matches", 0))
                        except Exception:
                            pass
                    daemon_ref.record_flow(
                        "phantom",
                        daemon_ref.config.node_name,
                        daemon_ref.config.peer_name or daemon_ref.config.node_name,
                        "SPOTLIGHT",
                        wire_bytes=max(32, len(q) + tot_matches * 64),
                        elapsed_ms=float(res.get("elapsed_ms", 0.0)),
                        detail=f"q={q!r} hits={tot_matches}",
                        ok=True,
                    )
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "node_name": daemon_ref.config.node_name,
                            "query": q,
                            "indexed_files": res.get("indexed_files", 0),
                            "total_matches": tot_matches,
                            "hits": hits[:limit],
                            "elapsed_ms": res.get("elapsed_ms", 0.0),
                        },
                    )
                    return
                if parsed.path == "/api/phantom/status":
                    self._send_json(200, daemon_ref.phantom_status())
                    return
                if parsed.path == "/api/vsa/stats":
                    self._send_json(200, daemon_ref.vsa_memory.stats())
                    return
                if parsed.path == "/api/vsa/export":
                    qs = urllib.parse.parse_qs(parsed.query)
                    dom = (qs.get("domain") or [""])[0].strip() or None
                    lim = int((qs.get("limit") or ["500"])[0] or 500)
                    since = (qs.get("since") or [""])[0].strip() or None
                    if self.headers.get("Accept") == "application/x-ndjson":
                        self.send_response(200)
                        self.send_header("Content-Type", "application/x-ndjson")
                        self.send_header("Transfer-Encoding", "chunked")
                        self.send_header("Vary", "Accept")
                        self.end_headers()
                        count = 0
                        try:
                            for row in daemon_ref.vsa_memory.iter_export(domain=dom, limit=lim, since=since):
                                line = json.dumps(row, ensure_ascii=False).encode("utf-8")
                                self._write_http_chunk(line + b"\n")
                                count += 1
                            self._write_http_chunk(json.dumps({"end": count}).encode("ascii") + b"\n")
                            self.wfile.write(b"0\r\n\r\n")
                        except OSError:
                            self.close_connection = True
                        return
                    self._send_json(
                        200,
                        {"ok": True, "items": daemon_ref.vsa_memory.export_items(domain=dom, limit=lim, since=since)},
                    )
                    return
                if parsed.path == "/api/trinity/governor":
                    self._send_json(200, daemon_ref.host_governor.evaluate_state())
                    return
                if parsed.path == "/api/trinity/status":
                    self._send_json(200, daemon_ref.trinity.snapshot(refresh=True))
                    return
                if parsed.path == "/api/trinity/proofs":
                    qs = urllib.parse.parse_qs(parsed.query)
                    lim = int((qs.get("limit") or ["20"])[0] or 20)
                    self._send_json(200, daemon_ref.trinity.list_proofs(limit=lim))
                    return
                if parsed.path == "/api/overmind/state":
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "node_id": daemon_ref.config.node_name,
                            "crdt": daemon_ref.overmind.crdt.snapshot(),
                            "pulse": daemon_ref.overmind.pulse.stats(),
                            "flight_recorder": daemon_ref.overmind.flight_recorder.status(),
                        },
                    )
                    return
                if parsed.path == "/api/overmind/pulse":
                    qs = urllib.parse.parse_qs(parsed.query)
                    since_seq = int((qs.get("since_seq") or ["0"])[0] or 0)
                    lim = int((qs.get("limit") or ["50"])[0] or 50)
                    self._send_json(200, daemon_ref.overmind.pulse.poll(since_seq=since_seq, limit=lim))
                    return
                if parsed.path == "/api/overmind/flight-recorder":
                    self._send_json(200, daemon_ref.overmind.flight_recorder.status())
                    return
                if parsed.path == "/api/midbrain/status":
                    self._send_json(200, daemon_ref.overmind.midbrain.status())
                    return
                if parsed.path == "/api/symbiote/status":
                    self._send_json(200, daemon_ref.overmind.symbiote.status())
                    return
                if parsed.path == "/api/symbiote/blob/get":
                    qs = urllib.parse.parse_qs(parsed.query)
                    bkey = str((qs.get("key") or [""])[0] or "").strip()
                    raw = daemon_ref.overmind.symbiote.get_blob(bkey)
                    if raw is None:
                        self._send_json(404, {"ok": False, "error": "not_found", "key": bkey})
                    else:
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "key": bkey,
                                "raw_bytes_len": len(raw),
                                "data_b64": base64.b64encode(raw).decode("ascii"),
                            },
                        )
                    return
                if parsed.path == "/api/symbiote/kv-affinity":
                    qs = urllib.parse.parse_qs(parsed.query)
                    sid = str((qs.get("session_id") or [""])[0] or "").strip()
                    self._send_json(200, daemon_ref.overmind.symbiote.get_kv_affinity(sid))
                    return
                if parsed.path in (
                    "/api/pty/list",
                    "/api/pty/read",
                    "/api/fs/list",
                    "/api/fs/stat",
                    "/api/fs/read",
                    "/api/fs/git-status",
                    "/api/medic/status",
                    "/api/portal/list",
                    "/api/portal/item",
                    "/api/synergy/status",
                    "/api/synergy/bounties",
                    "/api/synergy/burn-scan",
                    "/api/omega/status",
                    "/api/singularity/status",
                    "/api/hyperdrive/status",
                    "/api/hyperdrive/nvme-meta",
                    "/api/hyperdrive/nvme-block",
                    "/api/hyperdrive/cas",
                    "/api/hyperdrive/hub",
                    "/api/hyperdrive/handoff",
                    "/api/galactic/status",
                ):
                    qs = urllib.parse.parse_qs(parsed.query)
                    if daemon_ref._should_proxy("local=1" in parsed.query):
                        try:
                            sc, ct, rb = daemon_ref.proxy_request("GET", self.path, timeout_s=10.0)
                            self._send_bytes(sc, ct, rb)
                        except Exception as exc:
                            self._send_json(502, {"error": str(exc)})
                        return
                    try:
                        if parsed.path == "/api/pty/list":
                            self._send_json(200, {"sessions": daemon_ref.ghost_pty.list_sessions()})
                        elif parsed.path == "/api/pty/read":
                            sid = qs.get("session_id", [""])[0]
                            cur = int(qs.get("cursor", ["0"])[0])
                            wait_ms = int(qs.get("wait_ms", ["350"])[0])
                            self._send_json(200, daemon_ref.ghost_pty.read_output(sid, cursor=cur, wait_ms=wait_ms))
                        elif parsed.path == "/api/fs/list":
                            rp = qs.get("path", [""])[0]
                            out = daemon_ref.ghost_fs.list_dir(rp)
                            if qs.get("with_self", ["0"])[0] == "1":
                                out["self_entry"] = daemon_ref.ghost_fs.stat_entry(rp)
                            self._send_json(200, out)
                        elif parsed.path == "/api/fs/stat":
                            rp = qs.get("path", [""])[0]
                            self._send_json(200, daemon_ref.ghost_fs.stat_entry(rp))
                        elif parsed.path == "/api/fs/read":
                            rp = qs.get("path", [""])[0]
                            self._send_json(200, daemon_ref.ghost_fs.read_file(rp))
                        elif parsed.path == "/api/fs/git-status":
                            rp = qs.get("repo", [""])[0]
                            self._send_json(200, daemon_ref.ghost_fs.git_status(rp))
                        elif parsed.path == "/api/medic/status":
                            self._send_json(200, daemon_ref.medic.status())
                        elif parsed.path == "/api/portal/list":
                            self._send_json(200, {"items": daemon_ref.drop_portal.list_items()})
                        elif parsed.path == "/api/portal/item":
                            iid = qs.get("item_id", [""])[0]
                            meta, raw_data = daemon_ref.drop_portal.get_item(iid)
                            if qs.get("raw", ["0"])[0] == "1":
                                self._send_bytes(200, str(meta.get("mime", "application/octet-stream")), raw_data)
                            else:
                                self._send_json(200, {**meta, "data_b64": base64.b64encode(raw_data).decode("ascii")})
                        elif parsed.path == "/api/synergy/status":
                            self._send_json(200, daemon_ref.synergy.evaluate_quota_arbiter(apply_policy=False))
                        elif parsed.path == "/api/synergy/bounties":
                            lim = int(qs.get("limit", ["25"])[0])
                            self._send_json(200, daemon_ref.synergy.list_ready_bounties(limit=lim))
                        elif parsed.path == "/api/synergy/burn-scan":
                            rep_th = int(qs.get("repeat_threshold", ["3"])[0])
                            self._send_json(200, daemon_ref.synergy.scan_solver_burn_loops(repeat_threshold=rep_th))
                        elif parsed.path == "/api/omega/status":
                            from .native import v7_native_caps

                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "version": "7.0.0",
                                    "node_name": daemon_ref.config.node_name,
                                    "role": daemon_ref.config.role,
                                    "native_v7": v7_native_caps(),
                                    "os_tun_caps": detect_os_tun_caps(),
                                    "fs_mount_caps": detect_fs_mount_caps(),
                                    "remote_ram": daemon_ref.remote_ram.stats(),
                                },
                            )
                        elif parsed.path == "/api/singularity/status":
                            from .native import v7_native_caps, v8_native_caps

                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "version": "8.0.0",
                                    "node_name": daemon_ref.config.node_name,
                                    "role": daemon_ref.config.role,
                                    "native_v7": v7_native_caps(),
                                    "native_v8": v8_native_caps(),
                                    "pir_db_loaded": daemon_ref._pir_slab is not None,
                                    "time_warp_throttled": daemon_ref.time_warp.throttled,
                                    "zero_weight": get_zero_weight_status(),
                                },
                            )
                        elif parsed.path == "/api/hyperdrive/status":
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "version": "12.0.0",
                                    "node_name": daemon_ref.config.node_name,
                                    "role": daemon_ref.config.role,
                                    "native_v9": v9_native_caps(),
                                    "mount_drivers": probe_mount_drivers(),
                                    "accelerators": probe_accelerators(),
                                    "hw_encoders": probe_hw_encoders(),
                                    "cas_stats": daemon_ref._get_v9_cas().stats(),
                                    "hub_count": len(daemon_ref._get_v9_hub().list_items(limit=64)),
                                    "zero_weight": get_zero_weight_status(),
                                },
                            )
                        elif parsed.path == "/api/hyperdrive/nvme-meta":
                            raw_root = qs.get("root", [""])[0]
                            target_root = daemon_ref._assert_path_allowed(raw_root) if raw_root else daemon_ref.ghost_fs.root_dir
                            nvme = daemon_ref._get_v9_nvme()
                            cnt = nvme.mirror.scan_root(target_root, max_entries=1024)
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "node_name": daemon_ref.config.node_name,
                                    "root": str(target_root),
                                    "count": cnt,
                                    "entries": nvme.mirror.export_snapshot(limit=512),
                                },
                            )
                        elif parsed.path == "/api/hyperdrive/nvme-block":
                            raw_path = qs.get("path", [""])[0]
                            if not raw_path:
                                raise ValueError("path query parameter is required")
                            cand = daemon_ref._assert_path_allowed(raw_path)
                            if ".git" in cand.parts:
                                raise PermissionError("Access to .git denied")
                            if not cand.is_file():
                                raise FileNotFoundError(str(cand))
                            off = max(0, int(qs.get("offset", ["0"])[0]))
                            ln = max(1, min(262144, int(qs.get("length", ["32768"])[0])))
                            with open(cand, "rb") as fh:
                                fh.seek(off)
                                blk = fh.read(ln)
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "path": str(cand),
                                    "offset": off,
                                    "size": len(blk),
                                    "sha256": hashlib.sha256(blk).hexdigest(),
                                    "data_b64": base64.b64encode(blk).decode("ascii"),
                                },
                            )
                        elif parsed.path == "/api/hyperdrive/cas":
                            key_q = qs.get("key", [""])[0].strip().lower()
                            if not key_q:
                                self._send_json(200, {"ok": True, "stats": daemon_ref._get_v9_cas().stats()})
                            else:
                                raw_c = daemon_ref._get_v9_cas().get(key_q)
                                if raw_c is None:
                                    self._send_json(404, {"error": "CAS key not found"})
                                else:
                                    self._send_json(
                                        200,
                                        {
                                            "ok": True,
                                            "key": key_q,
                                            "raw_bytes": len(raw_c),
                                            "data_b64": base64.b64encode(raw_c).decode("ascii"),
                                        },
                                    )
                        elif parsed.path == "/api/hyperdrive/hub":
                            lim = max(1, min(64, int(qs.get("limit", ["25"])[0])))
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "node_name": daemon_ref.config.node_name,
                                    "items": daemon_ref._get_v9_hub().list_items(limit=lim),
                                },
                            )
                        elif parsed.path == "/api/hyperdrive/handoff":
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "node_name": daemon_ref.config.node_name,
                                    "tasks": daemon_ref._get_v9_handoff().list_tasks(),
                                },
                            )
                        elif parsed.path == "/api/galactic/status":
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "version": "12.0.0",
                                    "node_name": daemon_ref.config.node_name,
                                    "role": daemon_ref.config.role,
                                    "native_v9": v9_native_caps(),
                                    "native_v12": v12_native_caps(),
                                    "zero_weight": get_zero_weight_status(),
                                },
                            )
                    except PermissionError as pe:
                        self._send_json(403, {"error": str(pe)})
                    except FileNotFoundError as fnf:
                        self._send_json(404, {"error": str(fnf)})
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return
                if parsed.path == "/api/nat/profile":
                    self._send_json(200, discover_nat_profile())
                    return
                if parsed.path == "/api/nat/session":
                    qs = urllib.parse.parse_qs(parsed.query)
                    tok = qs.get("token", [""])[0]
                    st = daemon_ref.nat_responder.get_session(tok)
                    self._send_json(200 if st else 404, st or {"error": "Session not found"})
                    return
                if parsed.path == "/api/edge/stats":
                    self._send_json(200, daemon_ref.edge_stats())
                    return
                if parsed.path == "/api/sentinel/status":
                    if (
                        daemon_ref.config.role == "controller"
                        and daemon_ref.config.peer_ipv4
                        and "local=1" not in parsed.query
                    ):
                        try:
                            rem = _http_get_json(f"{daemon_ref.peer_http_base()}/api/sentinel/status", timeout_s=4.0)
                            self._send_json(200, rem)
                            return
                        except Exception:
                            pass
                    self._send_json(200, daemon_ref.sentinel.latest_status())
                    return
                if parsed.path == "/api/search/stats":
                    local_only = "1" in urllib.parse.parse_qs(parsed.query).get("local", [])
                    self._send_json(200, daemon_ref.search_stats(local_only=local_only))
                    return
                if parsed.path == "/api/backup/list":
                    self._send_json(200, {"backups": list_holo_backups(daemon_ref.backup_root)})
                    return
                if parsed.path == "/api/backup/shard":
                    qs = urllib.parse.parse_qs(parsed.query)
                    bid = sanitize_workspace_id(qs.get("backup_id", [""])[0])
                    idx_s = qs.get("idx", ["1"])[0]
                    if idx_s not in ("0", "1", "2"):
                        self._send_json(400, {"error": "Invalid shard idx"})
                        return
                    bdir = (daemon_ref.backup_root / bid).resolve()
                    if daemon_ref.backup_root.resolve() not in bdir.parents:
                        self._send_json(403, {"error": "Invalid backup_id"})
                        return
                    cand = bdir / ("export_shard_2.chshard" if idx_s == "2" and (bdir / "export_shard_2.chshard").is_file() else f"shard_{idx_s}.chshard")
                    if not cand.is_file():
                        self._send_json(404, {"error": "Shard not found"})
                        return
                    self._send_shard(cand)
                    return
                if parsed.path == "/api/status":
                    _, raw_json, etag = daemon_ref.get_cached_status()
                    inm = (self.headers.get("If-None-Match") or "").strip()
                    if inm == etag:
                        self.send_response(304)
                        self.send_header("ETag", etag)
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    compress = len(raw_json) >= 512 and self._accepts_gzip()
                    self._send_bytes(
                        200,
                        "application/json; charset=utf-8",
                        daemon_ref._gzip_status(raw_json) if compress else raw_json,
                        extra_headers={"ETag": etag, "Cache-Control": "no-cache"},
                        gzip_encoded=compress,
                    )
                    return
                if parsed.path == "/api/cluster/report":
                    qs = urllib.parse.parse_qs(parsed.query)
                    fmt = qs.get("format", ["json"])[0]
                    st_payload, _, _ = daemon_ref.get_cached_status()
                    if fmt == "md":
                        md_bytes = format_cluster_markdown_report(st_payload).encode("utf-8")
                        self._send_bytes(
                            200,
                            "text/markdown; charset=utf-8",
                            md_bytes,
                            extra_headers={"Content-Disposition": 'inline; filename="chimera_eval_report.md"'},
                        )
                        return
                    self._send_json(
                        200,
                        {
                            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                            "version": "12.0.0",
                            "cluster": st_payload.get("cluster", {}),
                            "status": st_payload,
                        },
                    )
                    return
                if parsed.path == "/api/immortal/result":
                    qs = urllib.parse.parse_qs(parsed.query)
                    sid = int(qs.get("stream_id", ["0"])[0])
                    st = (
                        daemon_ref._immortal_rx.get_recent_stats(sid)
                        if daemon_ref._immortal_rx is not None
                        else None
                    )
                    self._send_json(200, {"found": st is not None, **(st or {})})
                    return
                if parsed.path == "/api/raw_query_file":
                    qs = urllib.parse.parse_qs(parsed.query)
                    req_path = qs.get("path", [daemon_ref.config.watched_query_file])[0] or "@synthetic"
                    try:
                        raw = daemon_ref._query_srv._load_target_bytes(req_path)  # type: ignore[union-attr]
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self._send_json(404, {"error": "Not found"})

            def do_POST(self) -> None:
                if not self._allow_management_request() or self._proxy_virtual_host():
                    return
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/remote/fs/upload":
                    from .platform import file_beam as _fb

                    _fb.handle_fs_upload(self, daemon_ref, parsed, _REMOTE_KEEPALIVE_POOL)
                    return
                if parsed.path == "/remote/fs/beam":
                    from .platform import file_beam as _fb

                    try:
                        raw_bm = self._read_body()
                        body_bm = json.loads(raw_bm.decode("utf-8") or "{}") if raw_bm.strip() else {}
                        if not isinstance(body_bm, dict):
                            body_bm = {}
                    except Exception:
                        self._send_json(400, {"ok": False, "error": "invalid_json"})
                        return
                    res_bm = _fb.start_beam_job(
                        daemon_ref,
                        _REMOTE_KEEPALIVE_POOL,
                        src_peer=str(body_bm.get("src_peer") or ""),
                        dst_peer=str(body_bm.get("dst_peer") or ""),
                        src_path=str(body_bm.get("src_path") or ""),
                        dst_dir=str(body_bm.get("dst_dir") or ""),
                        copy_clipboard=bool(body_bm.get("copy_clipboard", False)),
                    )
                    self._send_json(200 if res_bm.get("ok") else 400, res_bm)
                    return
                if parsed.path == "/remote/rtc/offer":
                    try:
                        raw_rtc = self._read_body()
                        body_rtc = json.loads(raw_rtc.decode("utf-8") or "{}") if raw_rtc.strip() else {}
                        if not isinstance(body_rtc, dict):
                            body_rtc = {}
                    except Exception:
                        self._send_json(400, {"ok": False, "error": "invalid_json"})
                        return
                    qs_rtc = urllib.parse.parse_qs(parsed.query)
                    force_local_rtc = (qs_rtc.get("local") or ["0"])[0] == "1"
                    peer_rtc = "" if force_local_rtc else str(body_rtc.get("peer") or body_rtc.get("target_peer") or "").strip()
                    mm = daemon_ref.platform.mycelium
                    if peer_rtc and peer_rtc.lower() != mm.node_name.lower():
                        resolved = _REMOTE_KEEPALIVE_POOL.resolve_peer_route(mm, peer_rtc)
                        if not resolved:
                            self._send_json(404, {"ok": False, "error": f"unknown_peer:{peer_rtc}"})
                            return
                        eps, sec, via_hub = resolved
                        fwd_hdrs = {"Content-Type": "application/json"}
                        if sec:
                            fwd_hdrs["X-Chimera-Peer-Auth"] = sec
                        last_err = "peer_unreachable"
                        fwd_url_rtc = "/remote/rtc/offer" if via_hub else "/remote/rtc/offer?local=1"
                        for ep in eps:
                            try:
                                st_u, _, b_u = _REMOTE_KEEPALIVE_POOL.request(
                                    str(ep).rstrip("/"),
                                    "POST",
                                    fwd_url_rtc,
                                    body=raw_rtc,
                                    headers=fwd_hdrs,
                                    timeout_s=10.0,
                                )
                                self._send_bytes(st_u, "application/json; charset=utf-8", b_u, extra_headers={"Cache-Control": "no-store"})
                                return
                            except Exception as exc:
                                last_err = str(exc)
                        _REMOTE_KEEPALIVE_POOL.invalidate_peer(peer_rtc)
                        self._send_json(502, {"ok": False, "error": f"rtc_proxy_failed:{last_err[:120]}"})
                        return
                    from .platform.rtc_bridge import handle_rtc_offer

                    ans = handle_rtc_offer(body_rtc)
                    self._send_json(200 if ans.get("ok") else 503, ans)
                    return
                if parsed.path == "/remote/input":
                    try:
                        raw_in = self._read_body()
                        body_in = json.loads(raw_in.decode("utf-8") or "{}") if raw_in.strip() else {}
                        if not isinstance(body_in, dict):
                            body_in = {}
                    except Exception:
                        self._send_json(400, {"ok": False, "error": "invalid_json"})
                        return
                    qs_in = urllib.parse.parse_qs(parsed.query)
                    force_local = (qs_in.get("local") or ["0"])[0] == "1"
                    peer_in = "" if force_local else str(body_in.get("peer") or body_in.get("target_peer") or "").strip()
                    mm = daemon_ref.platform.mycelium
                    if peer_in and peer_in.lower() != mm.node_name.lower():
                        resolved = _REMOTE_KEEPALIVE_POOL.resolve_peer_route(mm, peer_in)
                        if not resolved:
                            self._send_json(404, {"ok": False, "error": f"unknown_peer:{peer_in}"})
                            return
                        eps, sec, via_hub = resolved
                        fwd_hdrs = {"Content-Type": "application/json"}
                        if sec:
                            fwd_hdrs["X-Chimera-Peer-Auth"] = sec
                        last_err = "peer_unreachable"
                        fwd_url_in = "/remote/input" if via_hub else "/remote/input?local=1"
                        for ep in eps:
                            try:
                                st_u, _, b_u = _REMOTE_KEEPALIVE_POOL.request(
                                    str(ep).rstrip("/"),
                                    "POST",
                                    fwd_url_in,
                                    body=raw_in,
                                    headers=fwd_hdrs,
                                    timeout_s=4.5,
                                )
                                self._send_bytes(st_u, "application/json; charset=utf-8", b_u, extra_headers={"Cache-Control": "no-store"})
                                return
                            except Exception as exc:
                                last_err = str(exc)
                        _REMOTE_KEEPALIVE_POOL.invalidate_peer(peer_in)
                        self._send_json(502, {"ok": False, "error": f"input_proxy_failed:{last_err[:120]}"})
                        return
                    from .platform.remote_control import ui_action, ui_action_batch

                    if isinstance(body_in.get("batch"), list):
                        res_in = ui_action_batch(body_in["batch"])
                    else:
                        res_in = ui_action(
                            op=str(body_in.get("ui_op") or body_in.get("op") or ""),
                            x=int(body_in.get("x") or 0),
                            y=int(body_in.get("y") or 0),
                            x2=int(body_in.get("x2") or 0),
                            y2=int(body_in.get("y2") or 0),
                            dx=int(body_in.get("dx") or 0),
                            dy=int(body_in.get("dy") or 0),
                            delta=int(body_in.get("delta") or 0),
                            hdelta=int(body_in.get("hdelta") or 0),
                            hwnd=int(body_in.get("hwnd") or 0),
                            text=str(body_in.get("text") or ""),
                            keys=list(body_in.get("keys") or []),
                            double=bool(body_in.get("double", False)),
                            right=bool(body_in.get("right", False)),
                            button=str(body_in.get("button") or ""),
                            use_current=bool(body_in.get("use_current", False)),
                            press_enter=bool(body_in.get("press_enter", False)),
                            backspaces=int(body_in.get("backspaces") or 0),
                        )
                    self._send_json(200 if res_in.get("ok") else 400, res_in, extra_headers={"Cache-Control": "no-store"})
                    return
                if parsed.path == "/mcp":
                    code, resp_obj, hdrs = daemon_ref._mcp_post(self._read_body(), self.headers)
                    if resp_obj is None:
                        self.send_response(code)
                        for hk, hv in hdrs.items():
                            self.send_header(hk, hv)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self._send_json(code, resp_obj, extra_headers=hdrs)
                    return
                if parsed.path.startswith("/v1/hook/") or parsed.path.startswith("/v1/omega/hooks/"):
                    is_antigravity_wire = parsed.path.startswith("/v1/hook/")
                    prefix = "/v1/hook/" if is_antigravity_wire else "/v1/omega/hooks/"
                    event_name = parsed.path[len(prefix):].strip("/")
                    qs = urllib.parse.parse_qs(parsed.query)
                    strict_wire = is_antigravity_wire and (qs.get("verbose", ["0"])[0] != "1")
                    if not is_antigravity_wire and qs.get("strict", ["0"])[0] == "1":
                        strict_wire = True
                    try:
                        raw_hk = self._read_body()
                        hk_body = json.loads(raw_hk.decode("utf-8")) if raw_hk.strip() else {}
                        if not isinstance(hk_body, dict):
                            hk_body = {}
                    except Exception:
                        hk_body = {}
                    hk_res = daemon_ref.omega_spine.hooks.handle_event(
                        event_name,
                        hk_body,
                        strict_wire=strict_wire,
                    )
                    code = 404 if (isinstance(hk_res, dict) and str(hk_res.get("error", "")).startswith("unknown_hook_event:")) else 200
                    self._send_json(code, hk_res)
                    return
                if parsed.path == "/v1/omega/scout":
                    try:
                        from .omega_spine.streamable_mcp import build_surgical_scout_packet
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or body.get("workspace") or body.get("cwd") or "").strip()
                        if not repo_arg:
                            cid_q = str(body.get("conversation_id") or body.get("conversationId") or "").strip() or None
                            repo_arg = daemon_ref.omega_spine.sessions.get_workspace(cid_q) or ""
                        res = build_surgical_scout_packet(
                            repo_arg,
                            str(body.get("prompt") or body.get("query") or ""),
                            max_chars=int(body.get("max_chars") or 3600),
                            max_files=int(body.get("max_files") or 5),
                            max_hits_per_file=int(body.get("max_hits_per_file") or 6),
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/quota/stream-continuation":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        qs = daemon_ref.omega_spine.quota_shield
                        rec = qs.record_stream_continuation(
                            output_tokens=int(body.get("output_tokens") or body.get("outputTokens") or 0),
                            stream_calls=int(body.get("stream_calls") or body.get("streamCalls") or 1),
                            turns=int(body.get("turns") or 1),
                        )
                        rec["pure_gemini_economics"] = qs.status().get("pure_gemini_economics")
                        self._send_json(200, rec)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/speculate":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or body.get("workspace") or body.get("cwd") or "").strip()
                        if not repo_arg:
                            cid_q = str(body.get("conversation_id") or body.get("conversationId") or "").strip() or None
                            repo_arg = daemon_ref.omega_spine.sessions.get_workspace(cid_q) or ""
                        paths_arg = body.get("paths")
                        if paths_arg is None:
                            paths_arg = body.get("files") or []
                        syms_arg = body.get("symbols")
                        if syms_arg is None:
                            syms_arg = body.get("hints") or []
                        res = daemon_ref.omega_spine.ingest_speculation(
                            repo_arg,
                            paths=list(paths_arg) if isinstance(paths_arg, list) else [],
                            symbols=list(syms_arg) if isinstance(syms_arg, list) else [],
                            sync=bool(body.get("sync", False)),
                        )
                        # Close the open EAGLE feedback loop: also stage compact precog stash for next turn!
                        sid_arg = str(body.get("session_id") or body.get("sessionId") or "").strip()
                        if sid_arg and isinstance(paths_arg, list) and paths_arg:
                            try:
                                sz = getattr(daemon_ref.omega_spine, "singularity_zero", None)
                                if sz is not None:
                                    st_res = sz.materialize_eagle_stash(
                                        repo_arg,
                                        sid_arg,
                                        list(paths_arg)[:4],
                                        symbols=list(syms_arg)[:4] if isinstance(syms_arg, list) else [],
                                        max_chars=1200,
                                    )
                                    if isinstance(res, dict) and st_res.get("staged"):
                                        res["eagle_staged"] = True
                                        res["eagle_bundle_chars"] = st_res.get("bundle_chars", 0)
                            except Exception:
                                pass
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path in (
                    "/v1/omega/mnemosyne/record",
                    "/v1/omega/mnemosyne/excavate",
                    "/v1/omega/mnemosyne/regret",
                ):
                    mn = daemon_ref.omega_spine.mnemosyne
                    if mn is None:
                        self._send_json(503, {"ok": False, "error": "mnemosyne_cortex_unavailable"})
                        return
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        if parsed.path.endswith("/record"):
                            tier = str(body.get("tier") or "").strip()
                            repo_arg = str(body.get("repo") or "").strip()
                            content = str(body.get("content") or "").strip()
                            if not tier or not content:
                                self._send_json(400, {"ok": False, "error": "tier and content are required"})
                                return
                            res = mn.record_memory(
                                tier,
                                repo_arg,
                                content,
                                rationale=str(body.get("rationale") or ""),
                                file_path=str(body.get("file_path") or ""),
                                symbol=str(body.get("symbol") or ""),
                                symbol_sha256=str(body.get("symbol_sha256") or ""),
                                source=str(body.get("source") or "http"),
                                pinned=body.get("pinned"),
                                supersedes_id=body.get("supersedes_id"),
                                tags=list(body["tags"]) if isinstance(body.get("tags"), list) else None,
                            )
                        elif parsed.path.endswith("/excavate"):
                            from .omega_spine.hook_router import discover_default_brain_dir

                            brain_dir = str(body.get("brain_dir") or "").strip() or discover_default_brain_dir()
                            if not brain_dir:
                                self._send_json(400, {"ok": False, "error": "brain_dir is required"})
                                return
                            legacy_dir = body.get("legacy_chimera_dir")
                            if legacy_dir is None:
                                legacy_dir = str(Path.home() / ".chimera")
                            res = mn.excavate_transcripts(
                                brain_dir,
                                legacy_chimera_dir=legacy_dir or None,
                                limit=max(1, min(1000, int(body.get("limit") or 200))),
                            )
                        else:
                            mem_id = str(body.get("memory_id") or "").strip()
                            outcome = str(body.get("outcome") or "").strip()
                            if not mem_id or not outcome:
                                self._send_json(400, {"ok": False, "error": "memory_id and outcome are required"})
                                return
                            res = mn.record_memory_regret(
                                mem_id,
                                outcome,
                                delta_score=float(body.get("delta_score") or 0.0),
                                note=str(body.get("note") or ""),
                            )
                        self._send_json(200 if (not isinstance(res, dict) or res.get("ok", True)) else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/overdrive/wire-twin":
                    try:
                        from .omega_spine.codex_overdrive import simulate_http2_wire_stalls
                        raw_wt = self._read_body()
                        body_wt = json.loads(raw_wt.decode("utf-8") or "{}") if raw_wt.strip() else {}
                        if not isinstance(body_wt, dict):
                            body_wt = {}
                        res_wt = simulate_http2_wire_stalls(
                            list(body_wt.get("assets") or []),
                            bandwidth_mbps=float(body_wt.get("bandwidth_mbps") or 1.6),
                            rtt_ms=float(body_wt.get("rtt_ms") or 150.0),
                            cpu_slowdown=float(body_wt.get("cpu_slowdown") or 4.0),
                            frame_interval_ms=float(body_wt.get("frame_interval_ms") or 120.0),
                            max_concurrent_streams=int(body_wt.get("max_concurrent_streams") or 6),
                        )
                        self._send_json(200, res_wt)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/sentinel/sync":
                    try:
                        from .omega_spine.sentinel_mesh import get_sentinel_mesh_store
                        raw_s = self._read_body()
                        body_s = json.loads(raw_s.decode("utf-8") or "{}") if raw_s.strip() else {}
                        if not isinstance(body_s, dict):
                            body_s = {}
                        res_s = get_sentinel_mesh_store().sync_from_node(
                            source_node=str(body_s.get("source_node") or "local-relay"),
                            model_build_tag=str(body_s.get("model_build_tag") or ""),
                            antibodies=list(body_s.get("antibodies") or []),
                            metrics=dict(body_s.get("metrics") or {}),
                            peer_urls=list(body_s.get("peer_urls") or []),
                            replicate_to_peers=bool(body_s.get("replicate_to_peers", True)),
                        )
                        self._send_json(200, res_s)
                    except Exception as exc:
                        self._send_json(500, {"ok": False, "error": str(exc)})
                    return
                if parsed.path in ("/v1/omega/phoenix/reincarnate", "/v1/omega/phoenix/claim"):
                    try:
                        from .omega_spine.phoenix_reincarnation import get_phoenix_engine
                        phx = get_phoenix_engine()
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        cid_q = str(body.get("cid") or body.get("conversation_id") or "default").strip() or "default"
                        repo_q = str(body.get("repo") or daemon_ref.omega_spine.sessions.get_workspace(cid_q) or "").strip()
                        if parsed.path == "/v1/omega/phoenix/claim":
                            res_p = phx.claim_pending_soul(
                                cid_q,
                                repo_q,
                                soul_id=str(body.get("soul_id") or ""),
                                target_species=str(body.get("caller_source") or "http_claim"),
                                hive=daemon_ref.omega_spine.hive,
                            )
                        else:
                            hot_c = daemon_ref.omega_spine.hooks.get_session_hot_coords(cid_q)
                            res_p = phx.reincarnate_session(
                                cid_q,
                                repo_q,
                                mission=str(body.get("mission") or ""),
                                next_steps=list(body.get("next_steps") or []),
                                caller_source=str(body.get("caller_source") or "antigravity"),
                                spawn_antigravity=bool(body.get("spawn_antigravity", False)),
                                archive_old=bool(body.get("archive_old", True)),
                                title=str(body.get("title") or ""),
                                model=str(body.get("model") or ""),
                                project_id=str(body.get("project_id") or ""),
                                environment_id=str(body.get("environment_id") or ""),
                                ls_address=str(body.get("ls_address") or ""),
                                csrf_token=str(body.get("csrf_token") or ""),
                                hot_coords=hot_c,
                                hive=daemon_ref.omega_spine.hive,
                                mnemosyne=daemon_ref.omega_spine.mnemosyne,
                                quota_shield=daemon_ref.omega_spine.quota_shield,
                            )
                        self._send_json(200 if res_p.get("ok", True) else 403, res_p)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/quota/crystallize":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        cid_q = str(body.get("cid") or body.get("conversation_id") or "default").strip() or "default"
                        repo_q = str(body.get("repo") or daemon_ref.omega_spine.sessions.get_workspace(cid_q) or "").strip()
                        res = daemon_ref.omega_spine.quota_shield.crystallize_session(
                            cid_q,
                            repo=repo_q,
                            cortex=daemon_ref.omega_spine.cortex,
                            singularity=daemon_ref.omega_spine._singularity_zero,
                            reason=str(body.get("reason") or "http_manual"),
                            max_chars=int(body.get("max_chars") or 2200),
                            auto=False,
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/quota/pacer":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        res = daemon_ref.omega_spine.quota_shield.pacer_check(
                            cid=str(body.get("cid") or body.get("conversation_id") or ""),
                            repo=str(body.get("repo") or ""),
                            requested_workers=int(body.get("requested_workers") or 1),
                            active_workers=int(body["active_workers"]) if body.get("active_workers") is not None else None,
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/quota/auction":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        res = daemon_ref.omega_spine.quota_shield.auction_quota(
                            cid=str(body.get("cid") or body.get("conversation_id") or ""),
                            role=str(body.get("role") or "auto"),
                            requested_workers=int(body.get("requested_workers") or 1),
                            win_commit_pct=float(body.get("win_commit_pct") or 0.0),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/hot-reload":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        res = daemon_ref.hot_reload_omega_spine(dry_run=bool(body.get("dry_run", False)))
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/blackboard/post":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        res = daemon_ref.omega_spine.quota_shield.blackboard_post(
                            repo=str(body.get("repo") or ""),
                            topic=str(body.get("topic") or "handoff"),
                            summary=str(body.get("summary") or body.get("content") or ""),
                            author_agent=str(body.get("author_agent") or body.get("agent_id") or "agent"),
                            origin_node=str(body.get("origin_node") or ""),
                            files=list(body.get("files") or []),
                            file_hashes=body.get("file_hashes") if isinstance(body.get("file_hashes"), dict) else None,
                            verify_verdict=str(body.get("verify_verdict") or ""),
                            cortex=daemon_ref.omega_spine.cortex,
                            peer_url=str(body.get("peer_url") or ""),
                            replicate=bool(body.get("replicate", False)),
                            persist_snapshot=True,
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/blackboard/sync":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        inc_entries = body.get("entries") if isinstance(body.get("entries"), list) else []
                        repo_q = str(body.get("repo") or "").strip()
                        merged = daemon_ref.omega_spine.quota_shield.merge_blackboard_entries(
                            inc_entries,
                            persist_snapshot=True,
                        )
                        local_out = daemon_ref.omega_spine.quota_shield.blackboard_read(repo=repo_q, limit=64)
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "node": daemon_ref.omega_spine.quota_shield.node_name,
                                "added": merged["added"],
                                "skipped": merged["skipped"],
                                "entries": local_out["entries"],
                            },
                        )
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/guard/cycle":
                    gd = daemon_ref.omega_spine.guard
                    if gd is None:
                        self._send_json(503, {"ok": False, "error": "guard_evolver_unavailable"})
                        return
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        tquota_reqs = body.get("tquota_requests") if isinstance(body.get("tquota_requests"), list) else []
                        omega_st = (
                            body.get("omega_status")
                            if isinstance(body.get("omega_status"), dict)
                            else daemon_ref.omega_spine.exocortex_status()
                        )
                        res = gd.run_shadow_cycle(
                            tquota_reqs,
                            omega_st,
                            codex_endpoint=body.get("codex_endpoint") or None,
                            use_codex_arena=bool(body.get("use_codex_arena", False)),
                        )
                        self._send_json(200 if (not isinstance(res, dict) or res.get("ok", True)) else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/synapse/pipeline":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or "").strip()
                        if not repo_arg:
                            cid_q = str(body.get("conversation_id") or "").strip() or None
                            repo_arg = daemon_ref.omega_spine.sessions.get_workspace(cid_q) or ""
                        res = daemon_ref.omega_spine.hyper_synapse.run_pipeline(
                            repo_arg,
                            list(body.get("steps") or []),
                            conversation_id=str(body.get("conversation_id") or ""),
                            agent_id=str(body.get("agent_id") or "hyper-synapse"),
                            max_result_bytes=int(body.get("max_result_bytes") or 2560),
                            on_fail=str(body.get("on_fail") or "stop"),
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/synapse/codex_hand":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or "").strip()
                        if not repo_arg:
                            cid_q = str(body.get("conversation_id") or "").strip() or None
                            repo_arg = daemon_ref.omega_spine.sessions.get_workspace(cid_q) or ""
                        res = daemon_ref.omega_spine.hyper_synapse.codex_hand(
                            repo_arg,
                            str(body.get("task") or ""),
                            mode=str(body.get("mode") or "scout"),
                            files=list(body.get("files") or []),
                            symbols=list(body.get("symbols") or []),
                            relay_url=str(body.get("relay_url") or "").strip() or None,
                            target_model=str(body.get("target_model") or "gpt-6-luna"),
                            auth_token=str(body.get("auth_token") or ""),
                            timeout_s=float(body.get("timeout_s") or 20.0),
                            conversation_id=str(body.get("conversation_id") or ""),
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/synapse/auto_scout":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or "").strip()
                        if not repo_arg:
                            cid_q = str(body.get("conversation_id") or "").strip() or None
                            repo_arg = daemon_ref.omega_spine.sessions.get_workspace(cid_q) or ""
                        res = daemon_ref.omega_spine.hyper_synapse.auto_scout(
                            repo_arg,
                            list(body.get("files") or []),
                            str(body.get("task") or ""),
                            symbols=list(body.get("symbols") or []),
                            min_files=int(body.get("min_files") or 4),
                            relay_url=str(body.get("relay_url") or "").strip() or None,
                            tquota_admin_url=str(body.get("tquota_admin_url") or "").strip() or None,
                            target_model=str(body.get("target_model") or "gpt-6-luna"),
                            timeout_s=float(body.get("timeout_s") or 20.0),
                            conversation_id=str(body.get("conversation_id") or ""),
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/synapse/verify_shadow":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or "").strip()
                        if not repo_arg:
                            cid_q = str(body.get("conversation_id") or "").strip() or None
                            repo_arg = daemon_ref.omega_spine.sessions.get_workspace(cid_q) or ""
                        res = daemon_ref.omega_spine.hyper_synapse.verify_shadow(
                            repo_arg,
                            str(body.get("error_log") or body.get("content") or ""),
                            changed_files=list(body.get("changed_files") or body.get("files") or []),
                            min_log_chars=int(body.get("min_log_chars") or 4000),
                            relay_url=str(body.get("relay_url") or "").strip() or None,
                            tquota_admin_url=str(body.get("tquota_admin_url") or "").strip() or None,
                            target_model=str(body.get("target_model") or "gpt-6-luna"),
                            timeout_s=float(body.get("timeout_s") or 20.0),
                            conversation_id=str(body.get("conversation_id") or ""),
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/prometheus/distill":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or "").strip() or daemon_ref.omega_spine.sessions.get_workspace() or ""
                        res = daemon_ref.omega_spine.prometheus_zero.distill_failure_log(
                            repo_arg, str(body.get("error_log") or body.get("log") or ""),
                            max_chars=int(body.get("max_chars") or 1400),
                            traceback_lines=int(body.get("traceback_lines") or 16),
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/prometheus/precog":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or "").strip() or daemon_ref.omega_spine.sessions.get_workspace() or ""
                        res = daemon_ref.omega_spine.prometheus_zero.build_precog_bundle(
                            repo_arg, list(body.get("paths") or body.get("files") or []),
                            symbols=list(body.get("symbols") or []),
                            max_chars=int(body.get("max_chars") or 1200),
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/wormhole":
                    try:
                        from .omega_spine.devdrive_wormhole import (
                            mount_csharp_obj_wormhole,
                            unmount_csharp_obj_wormhole,
                        )

                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or "").strip() or daemon_ref.omega_spine.sessions.get_workspace() or ""
                        action_w = str(body.get("action") or "mount").strip().lower()
                        if action_w == "unmount":
                            res = unmount_csharp_obj_wormhole(repo_arg, restore_files=bool(body.get("restore_files", True)))
                        else:
                            res = mount_csharp_obj_wormhole(repo_arg, dev_drive=body.get("dev_drive"))
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/cryo":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        res = daemon_ref.omega_spine.iron_cage.cryo_sculpt_working_sets(
                            min_ws_mb=float(body.get("min_ws_mb") or 48.0),
                            idle_probe_ms=int(body.get("idle_probe_ms") or 120),
                            max_targets=int(body.get("max_targets") or 24),
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/cas/diff":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        cas = daemon_ref.omega_spine.mcp._get_merkle_cas()
                        res = cas.compute_missing(str(body.get("repo_name") or "workspace"), dict(body.get("files") or {}))
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/cas/push":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        cas = daemon_ref.omega_spine.mcp._get_merkle_cas()
                        res = cas.apply_delta_blobs(
                            str(body.get("repo_name") or "workspace"),
                            dict(body.get("blobs") or {}),
                            deleted=list(body.get("deleted") or []),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/darwin/dream":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        dd = daemon_ref.omega_spine.mcp._get_darwin_dreamer()
                        res = dd.run_dream_cycle(dev_root=body.get("dev_root") if isinstance(body, dict) else None)
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/prometheus/hologram":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or "").strip() or daemon_ref.omega_spine.sessions.get_workspace() or ""
                        res = daemon_ref.omega_spine.prometheus_zero.build_hologram_turn0_pack(
                            repo_arg, str(body.get("prompt") or body.get("query") or ""),
                            max_chars=int(body.get("max_chars") or 2400),
                            max_files=int(body.get("max_files") or 4),
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/prometheus/superposition":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or "").strip() or daemon_ref.omega_spine.sessions.get_workspace() or ""
                        res = daemon_ref.omega_spine.prometheus_zero.run_superposition_tournament(
                            repo_arg, list(body.get("candidates") or []),
                            body.get("verify_cmd") or body.get("cmd") or "",
                            timeout_s=float(body.get("timeout_s") or 45.0),
                            auto_commit=bool(body.get("auto_commit", True)),
                            task_note=str(body.get("task_note") or ""),
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/singularity/crystal":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or "").strip() or daemon_ref.omega_spine.sessions.get_workspace() or ""
                        if str(body.get("action") or "").strip().lower() == "recall":
                            res = daemon_ref.omega_spine.singularity_zero.recall_crystal(
                                repo_arg, exclude_session_id=str(body.get("exclude_session_id") or body.get("session_id") or "")
                            )
                        else:
                            res = daemon_ref.omega_spine.singularity_zero.publish_crystal(
                                repo_arg,
                                session_id=str(body.get("session_id") or ""),
                                crystal_text=str(body.get("crystal_text") or body.get("text") or ""),
                                files=list(body.get("files") or []),
                                symbols=list(body.get("symbols") or []),
                            )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/singularity/materialize":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or "").strip() or daemon_ref.omega_spine.sessions.get_workspace() or ""
                        if str(body.get("action") or "").strip().lower() == "pop":
                            res = daemon_ref.omega_spine.singularity_zero.pop_eagle_stash(
                                repo_arg, str(body.get("session_id") or "default")
                            )
                        else:
                            res = daemon_ref.omega_spine.singularity_zero.materialize_eagle_stash(
                                repo_arg,
                                str(body.get("session_id") or "default"),
                                list(body.get("paths") or body.get("files") or []),
                                symbols=list(body.get("symbols") or []),
                                max_chars=int(body.get("max_chars") or 1100),
                            )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/singularity/piggyback":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or "").strip() or daemon_ref.omega_spine.sessions.get_workspace() or ""
                        res = daemon_ref.omega_spine.singularity_zero.piggyback_tool_response(
                            repo_arg,
                            tool_name=str(body.get("tool_name") or body.get("toolName") or ""),
                            tool_args=body.get("tool_args") if isinstance(body.get("tool_args"), dict) else {},
                            tool_output=str(body.get("tool_output") or body.get("toolOutput") or ""),
                            is_error=bool(body.get("is_error") or body.get("isError", False)),
                            session_id=str(body.get("session_id") or body.get("sessionId") or ""),
                            max_chars=int(body.get("max_chars") or 2200),
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/singularity/vsa":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or "").strip() or daemon_ref.omega_spine.sessions.get_workspace() or ""
                        act = str(body.get("action") or "recall").strip().lower()
                        sz = daemon_ref.omega_spine.singularity_zero
                        if act == "record":
                            res = sz.vsa_record_episode(
                                repo_arg,
                                str(body.get("query") or body.get("symptom") or ""),
                                files=list(body.get("files") or []),
                                symbols=list(body.get("symbols") or []),
                                resolution=str(body.get("resolution") or ""),
                                verify_cmd=str(body.get("verify_cmd") or ""),
                                reward=float(body.get("reward") or 1.0),
                            )
                        elif act == "status":
                            res = sz.vsa_status()
                        else:
                            res = sz.vsa_recall_episode(
                                repo_arg,
                                str(body.get("query") or body.get("prompt") or ""),
                                top_k=int(body.get("top_k") or 3),
                                min_similarity=float(body.get("min_similarity") or 0.525),
                                max_chars=int(body.get("max_chars") or 1300),
                            )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/singularity/presolve":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        repo_arg = str(body.get("repo") or "").strip() or daemon_ref.omega_spine.sessions.get_workspace() or ""
                        res = daemon_ref.omega_spine.singularity_zero.cerebellum_presolve(
                            repo_arg,
                            str(body.get("task") or body.get("prompt") or body.get("query") or ""),
                            paths=list(body.get("paths") or body.get("files") or []),
                            error_log=str(body.get("error_log") or ""),
                            tier1_url=str(body.get("tier1_url") or "").strip() or None,
                            model=str(body.get("model") or "").strip() or None,
                            max_chars=int(body.get("max_chars") or 1800),
                            timeout_s=float(body.get("timeout_s") or 8.0),
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/darwin/evolve":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        if not isinstance(body, dict):
                            body = {}
                        res = daemon_ref.omega_spine.darwin.evolve_cycle(
                            observed_metrics=body.get("observed_metrics") if isinstance(body.get("observed_metrics"), dict) else None,
                            tquota_admin_url=str(body.get("tquota_admin_url") or "").strip() or None,
                            push_policy=bool(body.get("push_policy", True)),
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/cage":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        act = str(body.get("action") or "status").strip().lower()
                        cage = daemon_ref.omega_spine.iron_cage
                        if act == "sweep":
                            res = cage.cage_sweep_agent_children(
                                target_names=body.get("target_names"),
                                cpu_rate_pct=int(body.get("cpu_rate_pct") or 75),
                            )
                        elif act == "cage_pid":
                            res = cage.cage_worker_pid(
                                int(body.get("pid") or 0),
                                max_cores_mask=body.get("max_cores_mask"),
                                cpu_rate_pct=int(body.get("cpu_rate_pct") or 75),
                            )
                        elif act == "royal_ui":
                            res = cage.apply_royal_ui_tier(body.get("pids") or [])
                        elif act == "spawn":
                            res = cage.spawn_caged(
                                body.get("cmd") or "",
                                cwd=body.get("cwd") or None,
                                timeout_s=float(body.get("timeout_s") or 30.0),
                                cpu_rate_pct=int(body.get("cpu_rate_pct") or 75),
                                use_singleflight=bool(body.get("use_singleflight", False)),
                            )
                        else:
                            res = cage.status()
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/tournament":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        act = str(body.get("action") or "run").strip().lower()
                        trn = daemon_ref.omega_spine.tournament
                        if act == "promote" or (body.get("promote") and body.get("tournament_id")):
                            res = trn.promote_winner(str(body.get("tournament_id") or ""), force=bool(body.get("force", False)))
                        elif act == "status":
                            res = trn.status()
                        else:
                            res = trn.run(
                                repo=str(body.get("repo") or ""),
                                candidates=list(body.get("candidates") or []),
                                oracle_cmd=body.get("oracle_cmd"),
                                timeout_s=float(body.get("timeout_s") or 30.0),
                                isolation=str(body.get("isolation") or "auto"),
                            )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path in (
                    "/v1/omega/release/stage",
                    "/v1/omega/release/verify",
                    "/v1/omega/release/receive",
                    "/v1/omega/release/replicate",
                    "/v1/omega/release/desired",
                ):
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        rc = daemon_ref.omega_spine.release_conductor
                        if parsed.path.endswith("/stage"):
                            res = rc.stage_release(
                                str(body.get("source_dir") or body.get("repo") or ""),
                                epoch=body.get("epoch") or None,
                                verify=bool(body.get("verify", True)),
                                write_desired=bool(body.get("write_desired", False)),
                            )
                        elif parsed.path.endswith("/verify"):
                            res = rc.verify_standby(str(body.get("epoch") or ""))
                        elif parsed.path.endswith("/receive"):
                            res = rc.receive_release(body)
                        elif parsed.path.endswith("/replicate"):
                            res = rc.replicate_to_peer(
                                str(body.get("epoch") or ""),
                                str(body.get("peer_url") or ""),
                                write_desired=bool(body.get("write_desired", True)),
                            )
                        else:
                            res = rc.write_desired_manifest(
                                str(body.get("epoch") or ""),
                                rollback_epoch=body.get("rollback_epoch") or None,
                                verify_first=bool(body.get("verify_first", True)),
                            )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path == "/v1/omega/precog":
                    try:
                        raw_b = self._read_body()
                        body = json.loads(raw_b.decode("utf-8") or "{}") if raw_b.strip() else {}
                        act = str(body.get("action") or "status").strip().lower()
                        pc = daemon_ref.omega_spine.precog
                        cid = str(body.get("conversation_id") or "default")
                        repo_arg = str(body.get("repo") or "")
                        fpath = str(body.get("file_path") or body.get("path") or "")
                        if act == "schedule":
                            res = pc.schedule(
                                cid,
                                repo_arg,
                                fpath,
                                enable_dotnet_build=body.get("enable_dotnet_build"),
                                enable_pytest=body.get("enable_pytest"),
                            )
                        elif act == "verify":
                            res = pc.verify_file_now(
                                cid,
                                repo_arg,
                                fpath,
                                enable_dotnet_build=body.get("enable_dotnet_build"),
                                enable_pytest=body.get("enable_pytest"),
                            )
                        elif act == "consume":
                            diags = pc.consume_diagnostics(cid, repo_arg or None)
                            res = {"ok": True, "conversation_id": cid, "count": len(diags), "diagnostics": diags}
                        elif act == "blocking":
                            errs = pc.get_blocking_errors(cid, repo_arg or None)
                            res = {"ok": True, "conversation_id": cid, "has_blocking_errors": bool(errs), "errors": errs}
                        else:
                            res = pc.status()
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                if parsed.path in (
                    "/v1/openai/v1/chat/completions",
                    "/v1/openai/v1/responses",
                    "/v1/openai/v1/completions",
                ):
                    if daemon_ref.platform.handle_openai_post_stream(
                        self,
                        parsed,
                        self._read_body(),
                        self.headers,
                    ):
                        return
                if parsed.path.startswith("/v1/"):
                    try:
                        plat_res = daemon_ref.platform.handle_post(
                            parsed,
                            self._read_body(),
                            self.headers,
                            client_ip=str(self.client_address[0] if self.client_address else "127.0.0.1"),
                        )
                    except RuntimeError as exc:
                        if "substrate_closed" in str(exc):
                            self._send_json(503, {"ok": False, "error": "daemon_draining"})
                            return
                        raise
                    if plat_res is not None:
                        self._send_json(plat_res[0], plat_res[1])
                        return
                if parsed.path == "/api/tcp_sink":
                    t0 = time.perf_counter()
                    clen = int(self.headers.get("Content-Length", "0"))
                    rem = clen
                    hasher = hashlib.sha256()
                    while rem > 0:
                        chunk = self.rfile.read(min(65536, rem))
                        if not chunk:
                            break
                        hasher.update(chunk)
                        rem -= len(chunk)
                    ms = (time.perf_counter() - t0) * 1000.0
                    self._send_json(
                        200,
                        {"bytes": clen - rem, "sha256": hasher.hexdigest(), "server_ms": round(ms, 2)},
                    )
                    return

                if parsed.path == "/api/run":
                    sync = "sync=1" in parsed.query
                    if sync:
                        rep = daemon_ref.run_cycle(trigger="manual_dashboard")
                        self._send_json(200, rep)
                    else:
                        threading.Thread(
                            target=daemon_ref.run_cycle,
                            kwargs={"trigger": "manual_dashboard"},
                            daemon=True,
                        ).start()
                        self._send_json(202, {"queued": True})
                    return

                if parsed.path == "/api/cluster/ingest":
                    try:
                        body = json.loads(self._read_body().decode("utf-8"))
                        if not body.get("node_name") or not body.get("ts_local"):
                            self._send_json(400, {"error": "Missing node_name or ts_local"})
                            return
                        rid = daemon_ref.store.record_cluster_report(body)
                        daemon_ref.store.log_event(
                            "INFO",
                            "CLUSTER",
                            f"Ingested report #{rid} from {body.get('node_name')} score={body.get('health_score')}",
                        )
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, {"ok": True, "report_id": rid})
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/profile":
                    try:
                        body = json.loads(self._read_body().decode("utf-8"))
                        prof = str(body.get("active_profile", ""))
                        if prof not in VALID_PROFILES:
                            self._send_json(400, {"error": f"Invalid profile: {prof}"})
                            return
                        daemon_ref.config.active_profile = prof
                        daemon_ref.config.save(daemon_ref.ops_dir)
                        daemon_ref.store.log_event("INFO", "CONFIG", f"Switched profile -> {prof}")
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, {"active_profile": prof})
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/merkle/diff":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        ws_id = sanitize_workspace_id(str(body.get("workspace_id", "default")))
                        ws_dir = daemon_ref.merkle_root / ws_id
                        snap = ShadowMerkleIndex().scan(ws_dir)
                        diff = diff_manifests(
                            local_files=body.get("files", {}),
                            local_root=str(body.get("root_hash", "")),
                            remote_files=snap.files,
                            remote_root=snap.root_hash,
                        )
                        diff["remote_root_hash"] = snap.root_hash
                        diff["workspace_id"] = ws_id
                        self._send_json(200, diff)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/telepathy/train":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        fpath = str(body.get("file_path") or daemon_ref.config.watched_query_file or "@synthetic")
                        domain = str(body.get("domain", "default"))
                        raw = daemon_ref._query_srv._load_target_bytes(fpath)  # type: ignore[union-attr]
                        d = train_domain_dictionary([raw[: 512 * 1024]], domain=domain)
                        daemon_ref.telepathy_store.put(d)
                        daemon_ref.store.log_event(
                            "INFO", "TELEPATHY", f"Trained dict={d.dict_id} ({len(d.zdict)}B) for {domain}"
                        )
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, d.to_wire_dict())
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/live-merkle":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        ws_id = sanitize_workspace_id(str(body.get("workspace_id", "autopilot_demo")))
                        local_dir_arg = str(body.get("local_dir", ""))
                        if local_dir_arg:
                            target_dir = Path(local_dir_arg).resolve()
                        else:
                            target_dir = prepare_merkle_demo_workspace(daemon_ref.ops_dir)
                        peer_ip = daemon_ref.config.peer_ipv4 or "127.0.0.1"
                        peer_bport = (
                            daemon_ref.config.peer_beam_port
                            if daemon_ref.config.peer_ipv4
                            else daemon_ref.config.beam_port
                        )
                        peer_http = (
                            f"http://{peer_ip}:{daemon_ref.config.peer_dashboard_port}"
                            if daemon_ref.config.peer_ipv4
                            else f"http://127.0.0.1:{daemon_ref.http_addr[1]}"
                        )
                        rep1 = merkle_beam_sync(
                            peer_http_base=peer_http,
                            peer_beam_addr=(peer_ip, peer_bport),
                            local_dir=target_dir,
                            workspace_id=ws_id,
                            vault_dir=daemon_ref.ops_dir / "tx_vault",
                            shadow_dir=daemon_ref.ops_dir / "merkle_shadows",
                            est_loss=0.02,
                        )
                        rep2 = merkle_beam_sync(
                            peer_http_base=peer_http,
                            peer_beam_addr=(peer_ip, peer_bport),
                            local_dir=target_dir,
                            workspace_id=ws_id,
                            vault_dir=daemon_ref.ops_dir / "tx_vault",
                            shadow_dir=daemon_ref.ops_dir / "merkle_shadows",
                            est_loss=0.02,
                        )
                        rep1["second_pass_noop"] = rep2["noop"]
                        rep1["second_pass_ms"] = rep2["elapsed_ms"]
                        daemon_ref.store.log_event(
                            "INFO",
                            "MERKLE",
                            f"Sync ws={ws_id} changed={rep1['changed_files']}/{rep1['total_files']} wire={rep1['udp_wire_bytes']}B 2nd_noop={rep2['noop']}({rep2['elapsed_ms']}ms)",
                        )
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, rep1)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/live-fluid":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        op = str(body.get("op", "log_analytics"))
                        fpath = str(
                            body.get("file_path")
                            or daemon_ref.config.watched_query_file
                            or "@synthetic"
                        )
                        peer_ip = daemon_ref.config.peer_ipv4 or "127.0.0.1"
                        peer_qport = (
                            daemon_ref.config.peer_query_port
                            if daemon_ref.config.peer_ipv4
                            else daemon_ref.config.query_port
                        )
                        peer_http = (
                            f"http://{peer_ip}:{daemon_ref.config.peer_dashboard_port}"
                            if daemon_ref.config.peer_ipv4
                            else f"http://127.0.0.1:{daemon_ref.http_addr[1]}"
                        )
                        dd: DomainDictionary | None = daemon_ref.telepathy_store.latest_for_domain("watched_log")
                        if dd is None and bool(body.get("use_telepathy", True)) and op in ("filter_lines", "multi_grep", "log_analytics"):
                            try:
                                tr = _http_post_json(
                                    f"{peer_http}/api/telepathy/train",
                                    {"file_path": fpath, "domain": "watched_log"},
                                    timeout_s=8.0,
                                )
                                if tr.get("zdict_b64"):
                                    dd = DomainDictionary.from_wire_dict(tr)
                                    daemon_ref.telepathy_store.put(dd)
                            except Exception:
                                pass

                        plan = ComputePlan(
                            op=op,  # type: ignore[arg-type]
                            needle=str(body.get("needle", "ERROR")),
                            patterns=tuple(body.get("patterns", [])),
                            match_mode="all" if body.get("match_mode") == "all" else "any",
                            regex=bool(body.get("regex", False)),
                            ignore_case=bool(body.get("ignore_case", False)),
                            file_glob=str(body.get("file_glob", "*")),
                            sql=str(body.get("sql", "")),
                            max_rows=int(body.get("max_rows", 200)),
                            use_telepathy=bool(body.get("use_telepathy", True)),
                            dict_id=dd.dict_id if dd else "",
                        )
                        res, meta = remote_active_query(
                            (peer_ip, peer_qport),
                            file_path=fpath,
                            plan=plan,
                            est_loss=0.02,
                            timeout_s=15.0,
                            telepathy_store=daemon_ref.telepathy_store,
                            domain_dict=dd,
                        )
                        out = res.to_dict()
                        out.update(meta)
                        txt = res.output_bytes.decode("utf-8", errors="replace")
                        out["output_preview_text"] = txt[:1600]
                        daemon_ref.store.log_event(
                            "INFO",
                            "FLUID",
                            f"op={op} codec={meta.get('codec_mode')} wire={res.wire_bytes}B (-{res.wire_reduction_pct}%) {res.total_ms}ms",
                        )
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, out)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/live-immortal":
                    try:
                        peer_ip = daemon_ref.config.peer_ipv4 or "127.0.0.1"
                        if daemon_ref.config.peer_ipv4:
                            targets = [(peer_ip, daemon_ref.config.peer_immortal_v4_port)]
                            if daemon_ref.config.peer_ipv6 and daemon_ref.config.peer_immortal_v6_port > 0:
                                targets.append((daemon_ref.config.peer_ipv6, daemon_ref.config.peer_immortal_v6_port))
                            peer_http = f"http://{peer_ip}:{daemon_ref.config.peer_dashboard_port}"
                        else:
                            targets = [
                                ("127.0.0.1", daemon_ref.config.immortal_v4_port),
                                (
                                    "::1" if daemon_ref._immortal_rx and len(daemon_ref._immortal_rx.addrs) > 1 else "127.0.0.1",
                                    daemon_ref.config.immortal_v6_port
                                    if (daemon_ref._immortal_rx and len(daemon_ref._immortal_rx.addrs) > 1)
                                    else daemon_ref.config.immortal_v4_port,
                                ),
                            ]
                            peer_http = f"http://127.0.0.1:{daemon_ref.http_addr[1]}"

                        sid = (int(time.time()) % 200) + 20
                        payload = os.urandom(128 * 1024)
                        irep = ImmortalMultiPathSender(
                            targets, gen_k=32, initial_loss_hint=0.03
                        ).send_stream(
                            payload,
                            stream_id=sid,
                            timeout_s=12.0,
                            chaos_kill_lane=0 if len(targets) >= 2 else None,
                            chaos_kill_after_gens=1,
                        )
                        rx_check: dict[str, Any] = {}
                        for _ in range(5):
                            try:
                                rx_check = _http_get_json(
                                    f"{peer_http}/api/immortal/result?stream_id={sid}", timeout_s=2.0
                                )
                                if rx_check.get("found"):
                                    break
                            except Exception:
                                pass
                            time.sleep(0.05)
                        out = irep.to_dict()
                        out["lane_rx_counts"] = rx_check.get("lane_rx_counts", [])
                        out["peer_sha256_match"] = rx_check.get("sha256") == irep.sha256
                        daemon_ref.store.log_event(
                            "INFO",
                            "IMMORTAL",
                            f"lanes={irep.lanes_total} killed={irep.lanes_killed} tx={irep.lane_tx_counts} rx={out['lane_rx_counts']} ok={out['peer_sha256_match']}",
                        )
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, out)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/live-beam":
                    try:
                        peer_ip = daemon_ref.config.peer_ipv4 or "127.0.0.1"
                        peer_port = (
                            daemon_ref.config.peer_beam_port
                            if daemon_ref.config.peer_ipv4
                            else daemon_ref.config.beam_port
                        )
                        work = daemon_ref.ops_dir / "beam_work"
                        work.mkdir(parents=True, exist_ok=True)
                        bfile = work / "live_button_1mb.bin"
                        data = _build_incremental_sample(1024 * 1024, int(time.time()) % 10000)
                        bfile.write_bytes(data)
                        rep = beam_send(
                            (peer_ip, peer_port),
                            bfile,
                            vault_dir=daemon_ref.ops_dir / "tx_vault",
                            est_loss=0.02,
                            timeout_s=20.0,
                        )
                        daemon_ref.store.log_event(
                            "INFO",
                            "LIVE_BEAM",
                            f"Synced {rep.raw_bytes}B in {rep.elapsed_ms}ms (saved {rep.reduction_pct}%)",
                        )
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, rep.to_dict())
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/live-query":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        needle = str(body.get("needle", "ERROR"))
                        fpath = str(
                            body.get("file_path")
                            or daemon_ref.config.watched_query_file
                            or "@synthetic"
                        )
                        peer_ip = daemon_ref.config.peer_ipv4 or "127.0.0.1"
                        peer_qport = (
                            daemon_ref.config.peer_query_port
                            if daemon_ref.config.peer_ipv4
                            else daemon_ref.config.query_port
                        )
                        dd = daemon_ref.telepathy_store.latest_for_domain("watched_log")
                        res, meta = remote_active_query(
                            (peer_ip, peer_qport),
                            file_path=fpath,
                            plan=ComputePlan(
                                op="filter_lines",
                                needle=needle,
                                use_telepathy=True,
                                dict_id=dd.dict_id if dd else "",
                            ),
                            est_loss=0.02,
                            timeout_s=15.0,
                            telepathy_store=daemon_ref.telepathy_store,
                            domain_dict=dd,
                        )
                        daemon_ref.store.log_event(
                            "INFO",
                            "LIVE_QUERY",
                            f"needle={needle!r} matched={res.matched_records} wire_saved={res.wire_reduction_pct}% in {res.total_ms}ms",
                        )
                        daemon_ref.invalidate_status_cache()
                        out = res.to_dict()
                        out.update(meta)
                        self._send_json(200, out)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/exotic-audit":
                    try:
                        env = probe_environment()
                        if os.name == "nt":
                            rx = ChimeraReceiver(env, droplet_size=20)
                            offer = rx.start()
                            try:
                                tx = ChimeraSender(env, offer)
                                sample = b"CHIMERA-EXOTIC-AUDIT-" + os.urandom(64)
                                rec, rep = tx.send_metamorphic(
                                    rx, sample, FaultProfile(packet_drop_rate=0.2), timeout_s=8.0
                                )
                                res_obj = {
                                    "os": "windows",
                                    "active_realms": env.active_droplet_lanes(),
                                    "sha256_match": rec == sample and rep.sha256_match,
                                    "elapsed_ms": rep.elapsed_ms,
                                }
                            finally:
                                rx.close()
                        else:
                            res_obj = {
                                "os": "linux",
                                "active_realms": list(env.realms.keys()),
                                "note": "8-lane Windows quirks are Windows-specific; Linux runs C AVX2 HyperWire/DNA/Wormhole.",
                            }
                        daemon_ref.store.log_event("INFO", "EXOTIC", json.dumps(res_obj))
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, res_obj)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/nat/punch-offer":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        self._send_json(200, daemon_ref.nat_responder.start_session(body))
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/nat/bust":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        peer_base = str(body.get("peer_http") or daemon_ref.peer_http_base())
                        local_tm = bool(body.get("local_test_mode", not bool(daemon_ref.config.peer_ipv4)))
                        n_sock = int(body.get("num_sockets", 192 if not local_tm else 16))
                        spray = int(body.get("spray_count", 900 if not local_tm else 64))
                        res = attempt_direct_punch(
                            peer_http_base=peer_base,
                            num_sockets=n_sock,
                            spray_count=spray,
                            timeout_s=float(body.get("timeout_s", 3.5 if not local_tm else 1.5)),
                            local_test_mode=local_tm,
                        )
                        daemon_ref._last_nat_result = res
                        daemon_ref.store.log_event(
                            "INFO", "NAT_BUSTER", f"mode={res['fallback_mode']} {res['diagnosis']}"
                        )
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/edge/fetch":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        res = daemon_ref.edge_gateway.fetch(
                            app_id=str(body.get("app_id", "chimera")),
                            path=str(body.get("path", "/")),
                            query=str(body.get("query", "")),
                            method=str(body.get("method", "GET")),
                            body_b64=str(body.get("body_b64", "")),
                            content_type=str(body.get("content_type", "")),
                            allow_prefetch=bool(body.get("allow_prefetch", True)),
                            known_dict_ids=list(body.get("known_dict_ids", [])),
                        )
                        self._send_json(200, res)
                    except PermissionError as pe:
                        self._send_json(403, {"error": str(pe)})
                    except KeyError as ke:
                        self._send_json(404, {"error": str(ke)})
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/sentinel/scan":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        if (
                            daemon_ref.config.role == "controller"
                            and daemon_ref.config.peer_ipv4
                            and not bool(body.get("local_only", False))
                        ):
                            rem = _http_post_json(
                                f"{daemon_ref.peer_http_base()}/api/sentinel/scan",
                                {"local_only": True},
                                timeout_s=12.0,
                            )
                            self._send_json(200, rem)
                            return
                        rep = daemon_ref.sentinel.scan(daemon_ref.config)
                        daemon_ref.store.log_event(
                            "WARN" if rep["alert_count"] else "INFO",
                            "SENTINEL",
                            f"status={rep['status']} alerts={rep['alert_count']} logs={len(rep['logs_scanned'])} ({rep['elapsed_ms']}ms)",
                        )
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, rep)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/search/reindex":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        if (
                            not body.get("roots")
                            and not daemon_ref.config.search_roots
                            and daemon_ref.config.role == "controller"
                            and daemon_ref.config.peer_ipv4
                            and not bool(body.get("local_only", False))
                        ):
                            rem = _http_post_json(
                                f"{daemon_ref.peer_http_base()}/api/search/reindex",
                                {"local_only": True},
                                timeout_s=30.0,
                            )
                            self._send_json(200, rem)
                            return
                        raw_roots = body.get("roots")
                        if raw_roots:
                            roots = [daemon_ref._assert_path_allowed(str(r)) for r in raw_roots]
                        elif daemon_ref.config.search_roots:
                            roots = [Path(p) for p in daemon_ref.config.search_roots]
                        else:
                            roots = [Path(p) for p in daemon_ref.config.allowed_query_roots] or [daemon_ref.ops_dir]
                        rep = daemon_ref.code_search.incremental_index(roots)
                        if not rep["ok"]:
                            daemon_ref.store.log_event(
                                "WARN", "CODE_SEARCH",
                                f"Reindex deferred ({rep['error']}). Retained {rep['total_files']} files.",
                            )
                            self._send_json(200, rep)
                            return
                        daemon_ref.store.log_event(
                            "INFO",
                            "CODE_SEARCH",
                            f"Indexed {rep['total_files']} files (updated={rep['updated']}, skipped={rep['skipped_unchanged']}) in {rep['elapsed_ms']}ms",
                        )
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, rep)
                    except PermissionError as pe:
                        self._send_json(403, {"error": str(pe)})
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/search":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        if (
                            daemon_ref.config.peer_ipv4
                            and not bool(body.get("local_only", False))
                            and not daemon_ref.code_search.has_files()
                        ):
                            rem = _http_post_json(
                                f"{daemon_ref.peer_http_base()}/api/search",
                                {
                                    "query": body.get("query", ""),
                                    "limit": body.get("limit", 10),
                                    "repo": body.get("repo", ""),
                                    "local_only": True,
                                },
                                timeout_s=8.0,
                            )
                            self._send_json(200, rem)
                            return
                        res = daemon_ref.code_search.search(
                            query=str(body.get("query", "")),
                            limit=int(body.get("limit", 10)),
                            repo=str(body.get("repo", "")),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/backup/store-shard":
                    try:
                        ct = (self.headers.get("Content-Type") or "").lower()
                        raw_body = self._read_body()
                        if "application/json" in ct or raw_body.lstrip().startswith(b"{"):
                            obj = json.loads(raw_body.decode("utf-8"))
                            shard_bytes = base64.b64decode(str(obj["shard_b64"]).encode("ascii"))
                        else:
                            shard_bytes = raw_body
                        ack = store_received_shard(shard_bytes, daemon_ref.backup_root)
                        daemon_ref.store.log_event(
                            "INFO",
                            "HOLO_BACKUP",
                            f"Stored remote shard #{ack['shard_idx']} for {ack['backup_id']} ({ack['bytes']}B)",
                        )
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, ack)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/backup/create":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        raw_paths = body.get("paths")
                        if raw_paths:
                            targets = [daemon_ref._assert_path_allowed(str(p)) for p in raw_paths]
                        elif daemon_ref.config.backup_targets:
                            targets = [Path(p) for p in daemon_ref.config.backup_targets if Path(p).exists()]
                        else:
                            cfg_file = daemon_ref.ops_dir / "config.json"
                            if not cfg_file.exists():
                                daemon_ref.config.save(daemon_ref.ops_dir)
                            targets = [cfg_file]
                        peer_base = (
                            daemon_ref.peer_http_base()
                            if (daemon_ref.config.peer_ipv4 and not bool(body.get("no_sync", False)))
                            else ""
                        )
                        rep = create_holo_backup(
                            paths=targets,
                            backup_root=daemon_ref.backup_root,
                            backup_id=str(body.get("backup_id", "")),
                            peer_http_base=peer_base,
                        )
                        daemon_ref.store.log_event(
                            "INFO",
                            "HOLO_BACKUP",
                            f"Created (2,3) GF256 {rep['backup_id']} raw={rep['raw_bytes']}B shard={rep['shard_bytes']}B peer_synced={rep['peer_synced']}",
                        )
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, rep)
                    except PermissionError as pe:
                        self._send_json(403, {"error": str(pe)})
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/backup/restore":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        broot = daemon_ref.backup_root.resolve()
                        shards_raw = body.get("shard_paths", [])
                        if len(shards_raw) < 2:
                            self._send_json(400, {"error": "Provide at least 2 shard_paths"})
                            return
                        shard_paths: list[Path] = []
                        for sp in shards_raw:
                            cand = Path(str(sp)).resolve()
                            if broot not in cand.parents or not cand.is_file():
                                raise PermissionError(f"Invalid shard path outside backup_root: {sp}")
                            shard_paths.append(cand)
                        bid = sanitize_backup_id(str(body.get("backup_id", shard_paths[0].parent.name)))
                        out_dir = daemon_ref.backup_root / "restored" / bid
                        rep = restore_holo_backup(shard_paths, out_dir=out_dir)
                        self._send_json(200, rep)
                    except PermissionError as pe:
                        self._send_json(403, {"error": str(pe)})
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/phantom/offer":
                    try:
                        # Authenticate remote Phantom offers when a cluster peer.secret is configured
                        client_ip = str(self.client_address[0] if self.client_address else "")
                        is_loop = client_ip in ("127.0.0.1", "::1", "localhost")
                        if not is_loop or os.environ.get("CHIMERA_REQUIRE_PEER_AUTH") == "1":
                            from .platform.peer_guard import verify_peer_auth

                            if not verify_peer_auth(self.headers.get("X-Chimera-Peer-Auth")):
                                self._send_json(403, {"error": "phantom_peer_auth_required"})
                                return
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        if daemon_ref._phantom_srv is None:
                            self._send_json(503, {"error": "PhantomTunnelServer not enabled on node"})
                            return
                        self._send_json(200, daemon_ref._phantom_srv.accept_offer(body))
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/phantom/connect":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        if daemon_ref._phantom_client is None:
                            peer_ip = daemon_ref.config.peer_ipv4 or "127.0.0.1"
                            connect_forwards: dict[int, int] = {
                                int(daemon_ref.config.phantom_ssh_port): 22,
                                int(daemon_ref.config.phantom_http_port): int(daemon_ref.config.peer_dashboard_port or daemon_ref.http_addr[1]),
                            }
                            agy_fwd = int(getattr(daemon_ref.config, "phantom_agy_hub_port", 0))
                            agy_dst = int(getattr(daemon_ref.config, "agy_hub_port", 18318))
                            if agy_fwd > 0 and agy_dst > 0:
                                connect_forwards[agy_fwd] = agy_dst
                            daemon_ref._phantom_client = PhantomTunnelClient(
                                peer_http_base=daemon_ref.peer_http_base(),
                                peer_udp_ip=peer_ip,
                                peer_egress=daemon_ref.platform.egress.peer_ingress,
                                peer_fallback_port=int(daemon_ref.config.phantom_fallback_port),
                                forwards=connect_forwards,
                                local_test_mode=bool(body.get("local_test_mode", not bool(daemon_ref.config.peer_ipv4))),
                                allowed_reverse_ports=list(
                                    getattr(daemon_ref.config, "phantom_reverse_allowed_ports", [9780, 12500, 12504, 18318])
                                ) + [int(daemon_ref.http_addr[1])],
                            ).start_listeners()
                        res = daemon_ref._phantom_client.connect(
                            local_test_mode=bool(body.get("local_test_mode", daemon_ref._phantom_client.local_test_mode)),
                            num_sockets=int(body.get("num_sockets", 192)),
                            spray_count=int(body.get("spray_count", 900)),
                            timeout_s=float(body.get("timeout_s", 3.5)),
                        )
                        daemon_ref.store.log_event(
                            "INFO", "PHANTOM", f"mode={res['mode']} RTT={res['direct_rtt_ms']}ms conns={res['listeners']}"
                        )
                        daemon_ref.record_flow(
                            "phantom",
                            daemon_ref.config.node_name,
                            daemon_ref.config.peer_name or "svhome",
                            "PHANTOM_5MS",
                            wire_bytes=len(json.dumps(res)),
                            elapsed_ms=float(res.get("direct_rtt_ms", 0.0)),
                            detail=f"{res.get('mode')} ports={res.get('listeners')}",
                            ok=bool(res.get("connected")),
                        )
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/phantom/disconnect":
                    if daemon_ref._phantom_client is not None:
                        st = daemon_ref._phantom_client.disconnect()
                        daemon_ref.invalidate_status_cache()
                        self._send_json(200, st)
                    else:
                        self._send_json(200, {"connected": False, "mode": "DISCONNECTED"})
                    return

                if parsed.path in (
                    "/api/pty/create",
                    "/api/pty/write",
                    "/api/pty/resize",
                    "/api/pty/close",
                    "/api/fs/write",
                    "/api/medic/investigate",
                    "/api/medic/heal",
                    "/api/portal/drop",
                    "/api/portal/delete",
                    "/api/context/pack",
                    "/api/synergy/surgical-brief",
                    "/api/synergy/burn-scan",
                    "/api/synergy/circuit-break",
                    "/api/synergy/bounty-drop",
                    "/api/synergy/vault-backup",
                    "/api/synergy/arbiter",
                    "/api/omega/wasm-exec",
                    "/api/omega/ram-put",
                    "/api/omega/ram-get",
                    "/api/omega/slepian-sync",
                    "/api/omega/regen-vault",
                    "/api/singularity/pir-shard",
                    "/api/singularity/speculative-fetch",
                    "/api/singularity/crdt-merge",
                    "/api/singularity/dual-vault",
                    "/api/singularity/kolmogorov",
                    "/api/singularity/airgap",
                    "/api/singularity/swarm",
                    "/api/hyperdrive/grid-exec",
                    "/api/hyperdrive/handoff",
                    "/api/hyperdrive/nvme-delta",
                    "/api/hyperdrive/cas",
                    "/api/hyperdrive/hub",
                    "/api/galactic/frost-sign",
                    "/api/galactic/wasm-resume",
                    "/api/galactic/vsa-query",
                ):
                    raw_b = self._read_body()
                    try:
                        body = json.loads(raw_b.decode("utf-8") or "{}")
                    except Exception:
                        self._send_json(400, {"error": "Invalid JSON body"})
                        return
                    if daemon_ref._should_proxy(bool(body.get("local_only", False))):
                        try:
                            sc, ct, rb = daemon_ref.proxy_request("POST", self.path, body_bytes=raw_b, timeout_s=20.0)
                            self._send_bytes(sc, ct, rb)
                        except Exception as exc:
                            self._send_json(502, {"error": str(exc)})
                        return
                    try:
                        if parsed.path == "/api/pty/create":
                            self._send_json(
                                200,
                                daemon_ref.ghost_pty.create_session(
                                    cwd=str(body.get("cwd", "")),
                                    cols=int(body.get("cols", 100)),
                                    rows=int(body.get("rows", 30)),
                                ),
                            )
                        elif parsed.path == "/api/pty/write":
                            sid = str(body.get("session_id", ""))
                            data_b = base64.b64decode(body["data_b64"].encode("ascii")) if body.get("data_b64") else str(body.get("text", "")).encode("utf-8")
                            self._send_json(200, daemon_ref.ghost_pty.write_input(sid, data_b))
                        elif parsed.path == "/api/pty/resize":
                            self._send_json(
                                200,
                                daemon_ref.ghost_pty.resize(str(body.get("session_id", "")), int(body.get("cols", 100)), int(body.get("rows", 30))),
                            )
                        elif parsed.path == "/api/pty/close":
                            self._send_json(200, {"closed": daemon_ref.ghost_pty.close_session(str(body.get("session_id", "")))})
                        elif parsed.path == "/api/fs/write":
                            raw_f = base64.b64decode(body["content_b64"].encode("ascii")) if body.get("content_b64") else str(body.get("text", "")).encode("utf-8")
                            self._send_json(
                                200,
                                daemon_ref.ghost_fs.write_file(
                                    rel_path=str(body.get("path", "")),
                                    content=raw_f,
                                    expected_etag=str(body.get("expected_etag", "")),
                                ),
                            )
                        elif parsed.path == "/api/medic/investigate":
                            self._send_json(
                                200,
                                daemon_ref.medic.investigate(
                                    daemon_ref.config,
                                    file_path=str(body.get("file_path", "")),
                                    pattern=str(body.get("pattern", "ERROR")),
                                ),
                            )
                        elif parsed.path == "/api/medic/heal":
                            rep = daemon_ref.medic.run_playbook(
                                playbook_id=str(body.get("playbook_id", "")),
                                config=daemon_ref.config,
                                params=dict(body.get("params") or {}),
                                backup_root=daemon_ref.backup_root,
                                code_search=daemon_ref.code_search,
                            )
                            daemon_ref.store.log_event("INFO", "MEDIC", f"playbook={rep['playbook_id']} dry={rep['dry_run']} ({rep['elapsed_ms']}ms)")
                            daemon_ref.invalidate_status_cache()
                            self._send_json(200, rep)
                        elif parsed.path == "/api/portal/drop":
                            data_b = base64.b64decode(body["data_b64"].encode("ascii")) if body.get("data_b64") else str(body.get("text", "")).encode("utf-8")
                            meta = daemon_ref.drop_portal.put_item(
                                title=str(body.get("title", "drop")),
                                data=data_b,
                                kind=str(body.get("kind", "text")),
                                mime=str(body.get("mime", "text/plain; charset=utf-8")),
                                ttl_s=int(body["ttl_s"]) if body.get("ttl_s") else None,
                            )
                            daemon_ref.invalidate_status_cache()
                            self._send_json(200, meta)
                        elif parsed.path == "/api/portal/delete":
                            self._send_json(200, {"deleted": daemon_ref.drop_portal.delete_item(str(body.get("item_id", "")))})
                        elif parsed.path == "/api/context/pack":
                            res = pack_ai_context(
                                query=str(body.get("query", "")),
                                code_search=daemon_ref.code_search,
                                sentinel=daemon_ref.sentinel,
                                allowed_roots=daemon_ref._allowed_roots(),
                                repo=str(body.get("repo", "")),
                                max_chars=int(body.get("max_chars", 8000)),
                            )
                            self._send_json(200, res)
                        elif parsed.path == "/api/synergy/surgical-brief":
                            self._send_json(
                                200,
                                daemon_ref.synergy.build_surgical_brief(
                                    workspace_dir=str(body.get("workspace_dir", "")),
                                    issue_title=str(body.get("issue_title", "")),
                                    issue_body=str(body.get("issue_body", "")),
                                    max_chars=int(body.get("max_chars", 7200)),
                                    inject=bool(body.get("inject", False)),
                                ),
                            )
                        elif parsed.path == "/api/synergy/burn-scan":
                            self._send_json(
                                200,
                                daemon_ref.synergy.scan_solver_burn_loops(
                                    workspaces_root=str(body.get("workspaces_root", "")),
                                    repeat_threshold=int(body.get("repeat_threshold", 3)),
                                ),
                            )
                        elif parsed.path == "/api/synergy/circuit-break":
                            self._send_json(
                                200,
                                daemon_ref.synergy.trip_circuit_breaker(
                                    workspace_id=str(body.get("workspace_id", "")),
                                    drop_portal=daemon_ref.drop_portal,
                                    workspaces_root=str(body.get("workspaces_root", "")),
                                    repeat_threshold=int(body.get("repeat_threshold", 3)),
                                    terminate_stuck=bool(body.get("terminate_stuck", False)),
                                ),
                            )
                        elif parsed.path == "/api/synergy/bounty-drop":
                            self._send_json(
                                200,
                                daemon_ref.synergy.publish_bounty_to_portal(
                                    workspace_id=str(body.get("workspace_id", "")),
                                    drop_portal=daemon_ref.drop_portal,
                                    workspaces_root=str(body.get("workspaces_root", "")),
                                    dav_base=str(body.get("dav_base", "http://127.0.0.1:9788/dav")),
                                ),
                            )
                        elif parsed.path == "/api/synergy/vault-backup":
                            peer_url = str(body.get("peer_http_base") or (daemon_ref.peer_http_base() if daemon_ref.config.peer_ipv4 else ""))
                            rep_v = daemon_ref.synergy.backup_apex_vault(
                                backup_root=daemon_ref.backup_root,
                                peer_http_base=peer_url,
                                include_radar_db=bool(body.get("include_radar_db", True)),
                            )
                            daemon_ref.invalidate_status_cache()
                            self._send_json(200, rep_v)
                        elif parsed.path == "/api/synergy/arbiter":
                            self._send_json(
                                200,
                                daemon_ref.synergy.evaluate_quota_arbiter(apply_policy=bool(body.get("apply_policy", True))),
                            )
                        elif parsed.path == "/api/omega/wasm-exec":
                            wasm_b = (
                                base64.b64decode(body["wasm_b64"])
                                if body.get("wasm_b64")
                                else build_wasm_byte_counter_module(int(body.get("target_byte", 10)))
                            )
                            if body.get("input_b64"):
                                inp_b = base64.b64decode(body["input_b64"])
                            else:
                                inp_b = str(body.get("input_text") or ("INFO ok\nERR\n" * 300)).encode("utf-8")
                            vm = WasmActivePipe(max_steps=int(body.get("max_steps", 2_000_000)))
                            res = vm.execute_buffer(wasm_b, inp_b, fn_name=str(body.get("fn_name", "filter")))
                            res["executed_on"] = daemon_ref.config.node_name
                            self._send_json(200, res)
                        elif parsed.path == "/api/omega/ram-put":
                            pid = str(body.get("page_id") or "page_0")
                            if body.get("comp_hex"):
                                out = daemon_ref.remote_ram.put_page(
                                    pid,
                                    bytes.fromhex(str(body["comp_hex"])),
                                    raw_len=int(body.get("raw_len") or 4096),
                                    compressed=True,
                                )
                            else:
                                raw_b = base64.b64decode(body["data_b64"]) if body.get("data_b64") else str(body.get("text", "OMEGA_PAGE")).encode("utf-8")
                                out = daemon_ref.remote_ram.put_page(pid, raw_b, compressed=False)
                            out["node_name"] = daemon_ref.config.node_name
                            self._send_json(200, out)
                        elif parsed.path == "/api/omega/ram-get":
                            pid = str(body.get("page_id") or "page_0")
                            raw_only = bool(body.get("raw_only", False))
                            got = daemon_ref.remote_ram.get_page(pid, decompress=not raw_only)
                            if not got.get("ok"):
                                self._send_json(404, got)
                            elif raw_only:
                                self._send_json(
                                    200,
                                    {
                                        "ok": True,
                                        "page_id": pid,
                                        "raw_bytes": got["raw_bytes"],
                                        "stored_bytes": got["stored_bytes"],
                                        "comp_hex": got["comp"].hex(),
                                        "sha_blake2s": got["sha_blake2s"],
                                        "node_name": daemon_ref.config.node_name,
                                    },
                                )
                            else:
                                self._send_json(
                                    200,
                                    {
                                        "ok": True,
                                        "page_id": pid,
                                        "raw_bytes": got["raw_bytes"],
                                        "stored_bytes": got["stored_bytes"],
                                        "data_b64": base64.b64encode(got["data"]).decode("ascii"),
                                        "sha_blake2s": got["sha_blake2s"],
                                        "node_name": daemon_ref.config.node_name,
                                    },
                                )
                        elif parsed.path == "/api/omega/slepian-sync":
                            old_b = (
                                base64.b64decode(body["old_b64"])
                                if body.get("old_b64")
                                else str(body.get("old_text") or ("SLEPIAN_SYNC_BASE_" * 400)).encode("utf-8")
                            )
                            if body.get("packet_b64"):
                                pkt = base64.b64decode(body["packet_b64"])
                                dec = SlepianWolfSync.decode_blind_packet(old_b, pkt)
                            else:
                                if body.get("new_b64"):
                                    new_b = base64.b64decode(body["new_b64"])
                                else:
                                    tmp = bytearray(old_b)
                                    tmp[1024:1056] = b"OMEGA_0RTT_SLEPIAN_BLIND_PATCH_1"
                                    new_b = bytes(tmp)
                                pkt = SlepianWolfSync.encode_blind_packet(new_b, block_len=512, max_err_blocks=3)
                                dec = SlepianWolfSync.decode_blind_packet(old_b, pkt)
                                dec["bit_exact"] = dec.get("decoded") == new_b
                            dec_clean = {k: v for k, v in dec.items() if k != "decoded"}
                            if body.get("return_decoded"):
                                dec_clean["decoded_b64"] = base64.b64encode(dec.get("decoded", b"")).decode("ascii")
                            dec_clean["node_name"] = daemon_ref.config.node_name
                            self._send_json(200, dec_clean)
                        elif parsed.path == "/api/omega/regen-vault":
                            raw_b = base64.b64decode(body["data_b64"]) if body.get("data_b64") else str(body.get("text") or ("REGEN_VAULT_SECRET_" * 64)).encode("utf-8")
                            mv = RegeneratingMeshVault(k=int(body.get("k", 3)), n=int(body.get("n", 5)))
                            enc = mv.encode_shards(raw_b)
                            miss_idx = int(body.get("missing_idx", 1))
                            avail = [s for s in enc["shards"] if s["node_idx"] != miss_idx][: mv.k]
                            healed = mv.repair_missing_shard(avail, target_node_idx=miss_idx)
                            rec = mv.decode_shards([healed] + avail[: mv.k - 1])
                            self._send_json(
                                200,
                                {
                                    "ok": rec == raw_b and healed["sha256"] == enc["shards"][miss_idx]["sha256"],
                                    "k": mv.k,
                                    "n": mv.n,
                                    "healed_node": miss_idx,
                                    "repair_ms": healed["repair_ms"],
                                    "entropy": healed["entropy"],
                                    "shard_bytes": len(healed["data"]),
                                },
                            )
                        elif parsed.path == "/api/singularity/pir-shard":
                            from .native import pir_xor_query

                            n_rec = int(body.get("n_records", 2048))
                            r_len = int(body.get("rec_len", 512))
                            with daemon_ref._pir_lock:
                                if daemon_ref._pir_slab is None or len(daemon_ref._pir_slab) != n_rec * r_len:
                                    daemon_ref._pir_slab = build_deterministic_pir_db(n_rec, r_len)
                                db_buf = daemon_ref._pir_slab
                            q_bytes = bytes.fromhex(str(body["query_hex"])) if body.get("query_hex") else b"\x55" * ((n_rec + 7) // 8)
                            t_pir = time.perf_counter()
                            ans = pir_xor_query(db_buf, n_rec, r_len, q_bytes)
                            scan_ms = round((time.perf_counter() - t_pir) * 1000.0, 4)
                            self._send_json(
                                200,
                                {
                                    "ok": len(ans) == r_len,
                                    "node_name": daemon_ref.config.node_name,
                                    "n_records": n_rec,
                                    "rec_len": r_len,
                                    "ans_hex": ans.hex(),
                                    "scan_ms": scan_ms,
                                },
                            )
                        elif parsed.path == "/api/singularity/speculative-fetch":
                            key_name = str(body.get("key") or "mod_00.py")
                            ver_tag = str(body.get("version_tag") or "v1")
                            plen = max(16, min(65536, int(body.get("payload_len", 800))))
                            seed_b = (f"# remote {key_name} {ver_tag}\n".encode("utf-8") * ((plen // 20) + 3))[:plen]
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "node_name": daemon_ref.config.node_name,
                                    "key": key_name,
                                    "version_tag": ver_tag,
                                    "data_hex": seed_b.hex(),
                                    "sha256": hashlib.sha256(seed_b).hexdigest(),
                                },
                            )
                        elif parsed.path == "/api/singularity/crdt-merge":
                            out_c = MerkleCrdtShadowTwin.run_benchmark()
                            out_c["node_name"] = daemon_ref.config.node_name
                            self._send_json(200, out_c)
                        elif parsed.path == "/api/singularity/dual-vault":
                            out_v = PlausibleDeniabilityVault.run_benchmark()
                            out_v["node_name"] = daemon_ref.config.node_name
                            self._send_json(200, out_v)
                        elif parsed.path == "/api/singularity/kolmogorov":
                            out_k = KolmogorovGrammarCodec.run_benchmark()
                            out_k["node_name"] = daemon_ref.config.node_name
                            self._send_json(200, out_k)
                        elif parsed.path == "/api/singularity/airgap":
                            out_a = AirGapFountainBridge.run_benchmark()
                            out_a["node_name"] = daemon_ref.config.node_name
                            self._send_json(200, out_a)
                        elif parsed.path == "/api/singularity/swarm":
                            out_s = SwarmAnycastMesh.run_benchmark()
                            out_s["node_name"] = daemon_ref.config.node_name
                            self._send_json(200, out_s)
                        elif parsed.path == "/api/hyperdrive/grid-exec":
                            kernel = str(body.get("kernel") or "")
                            p_b64 = str(body.get("payload_b64") or "")
                            raw_p = base64.b64decode(p_b64.encode("ascii")) if p_b64 else b""
                            s0 = int(body.get("start_step", 0))
                            s1 = int(body.get("end_step", 6))
                            init_hex = str(body.get("init_state_hex") or "")
                            out_g = execute_whitelisted_kernel(kernel, raw_p, s0, s1, init_hex)
                            out_g["node_name"] = daemon_ref.config.node_name
                            self._send_json(200, out_g)
                        elif parsed.path == "/api/hyperdrive/handoff":
                            out_ho = daemon_ref._get_v9_handoff().accept_and_resume(
                                task_id=str(body.get("task_id") or "handoff_task"),
                                kernel=str(body.get("kernel") or "lz4_compress_hash"),
                                payload_b64=str(body.get("payload_b64") or ""),
                                state_hex=str(body.get("state_hex") or ""),
                                resume_step=int(body.get("resume_step", 0)),
                                total_steps=int(body.get("total_steps", 6)),
                            )
                            out_ho["node_name"] = daemon_ref.config.node_name
                            self._send_json(200, out_ho)
                        elif parsed.path == "/api/hyperdrive/nvme-delta":
                            raw_path = str(body.get("path") or "")
                            if not raw_path:
                                raise ValueError("path is required")
                            cand = daemon_ref._assert_path_allowed(raw_path)
                            if ".git" in cand.parts:
                                raise PermissionError("Access to .git denied")
                            raw_d = base64.b64decode(str(body.get("data_b64") or "").encode("ascii"))
                            if len(raw_d) > 262144:
                                raise ValueError("Delta write exceeds 256 KB limit")
                            off_d = max(0, int(body.get("offset", 0)))
                            nvme = daemon_ref._get_v9_nvme()
                            rel_p = cand.name
                            wb = nvme.write_back_bytes(rel_p, off_d, raw_d)
                            wb["node_name"] = daemon_ref.config.node_name
                            self._send_json(200, wb)
                        elif parsed.path == "/api/hyperdrive/cas":
                            raw_c = base64.b64decode(str(body.get("data_b64") or "").encode("ascii"))
                            if len(raw_c) > 1024 * 1024:
                                raise ValueError("CAS object exceeds 1 MiB cap")
                            res_c = daemon_ref._get_v9_cas().put(raw_c)
                            res_c["node_name"] = daemon_ref.config.node_name
                            self._send_json(200, res_c)
                        elif parsed.path == "/api/hyperdrive/hub":
                            item = daemon_ref._get_v9_hub().push_item(
                                kind=str(body.get("kind") or "clipboard"),
                                title=str(body.get("title") or "Hub"),
                                text=str(body.get("text") or ""),
                                source_node=str(body.get("source_node") or daemon_ref.config.node_name),
                            )
                            self._send_json(200, {"ok": True, **item})
                        elif parsed.path == "/api/galactic/frost-sign":
                            commits = [
                                (int(c[0]), bytes.fromhex(str(c[1])), bytes.fromhex(str(c[2])))
                                for c in body["commits"]
                            ]
                            z = FrostThreshold2of3.partial_sign(
                                int(body["share_id"]),
                                int(str(body["secret_hex"]), 16),
                                {"d": int(str(body["nonce_d_hex"]), 16), "e": int(str(body["nonce_e_hex"]), 16)},
                                commits,
                                bytes.fromhex(str(body["group_pubkey_hex"])),
                                bytes.fromhex(str(body["message_hex"])),
                            )
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "node_name": daemon_ref.config.node_name,
                                    "share_id": int(body["share_id"]),
                                    "z_hex": hex(z)[2:],
                                },
                            )
                        elif parsed.path == "/api/galactic/wasm-resume":
                            ckpt = body.get("checkpoint")
                            if not isinstance(ckpt, dict) or not ckpt.get("wasm_b64"):
                                raise ValueError("Missing checkpoint or wasm_b64")
                            wasm_raw = base64.b64decode(str(ckpt["wasm_b64"]))
                            if len(wasm_raw) > 65536 or int(ckpt.get("mem_pages", 1)) > 4:
                                raise ValueError("WASM checkpoint exceeds sandbox cap")
                            vm = WasmLiveTeleportEngine(max_steps=500_000, max_mem_pages=4)
                            res = vm.execute_with_checkpoint(
                                wasm_raw,
                                b"",
                                fn_name=str(ckpt.get("fn_name") or "filter"),
                                checkpoint=ckpt,
                            )
                            res["node_name"] = daemon_ref.config.node_name
                            self._send_json(200, res)
                        elif parsed.path == "/api/galactic/vsa-query":
                            trials = max(1, min(200, int(body.get("trials", 50))))
                            corrupt_pct = max(0.0, min(0.45, float(body.get("corrupt_pct", 0.40))))
                            res = HyperdimensionalVsaMesh.run_benchmark(trials=trials, corrupt_pct=corrupt_pct)
                            res["node_name"] = daemon_ref.config.node_name
                            daemon_ref.record_flow(
                                "crypto",
                                daemon_ref.config.node_name,
                                daemon_ref.config.node_name,
                                "VSA_RECONSTRUCT",
                                wire_bytes=1250,
                                elapsed_ms=float(res.get("mean_query_ms", 0.0)),
                                detail=f"recall={res.get('recall_pct')}% ({trials}x40% dmg)",
                                ok=bool(res.get("ok")),
                            )
                            self._send_json(200, res)
                    except PermissionError as pe:
                        self._send_json(403, {"error": str(pe)})
                    except FileNotFoundError as fnf:
                        self._send_json(404, {"error": str(fnf)})
                    except FileExistsError as fee:
                        self._send_json(409, {"error": str(fee)})
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/omega/benchmark":
                    raw_b = self._read_body()
                    try:
                        body = json.loads(raw_b.decode("utf-8") or "{}")
                    except Exception:
                        self._send_json(400, {"error": "Invalid JSON body"})
                        return
                    try:
                        peer_base = (
                            daemon_ref.active_edge_peer_base()
                            if (daemon_ref.config.role == "controller" and not bool(body.get("local_only", False)))
                            else ""
                        )
                        rep = run_omega_benchmark(peer_http_base=peer_base)
                        self._send_json(200, rep)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/singularity/benchmark":
                    raw_b = self._read_body()
                    try:
                        body = json.loads(raw_b.decode("utf-8") or "{}")
                    except Exception:
                        self._send_json(400, {"error": "Invalid JSON body"})
                        return
                    try:
                        peer_base = (
                            daemon_ref.active_edge_peer_base()
                            if (daemon_ref.config.role == "controller" and not bool(body.get("local_only", False)))
                            else ""
                        )
                        rep = run_singularity_benchmark(peer_http_base=peer_base)
                        gc.collect()
                        self._send_json(200, rep)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/hyperdrive/benchmark":
                    raw_b = self._read_body()
                    try:
                        body = json.loads(raw_b.decode("utf-8") or "{}")
                    except Exception:
                        self._send_json(400, {"error": "Invalid JSON body"})
                        return
                    try:
                        peer_base = (
                            daemon_ref.active_edge_peer_base()
                            if (daemon_ref.config.role == "controller" and not bool(body.get("local_only", False)))
                            else ""
                        )
                        rep = run_hyperdrive_benchmark(peer_http_base=peer_base, root_dir=str(daemon_ref.ghost_fs.root_dir))
                        daemon_ref.record_flow(
                            "phantom",
                            daemon_ref.config.node_name,
                            daemon_ref.config.peer_name or "local",
                            "BENCH_V9",
                            wire_bytes=4096,
                            elapsed_ms=float(rep.get("total_ms", 0.0)),
                            detail=f"{rep.get('ideas_verified')}/{rep.get('ideas_total')} PASS",
                            ok=bool(rep.get("ok")),
                        )
                        gc.collect()
                        self._send_json(200, rep)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/galactic/benchmark":
                    raw_b = self._read_body()
                    try:
                        body = json.loads(raw_b.decode("utf-8") or "{}")
                    except Exception:
                        self._send_json(400, {"error": "Invalid JSON body"})
                        return
                    try:
                        peer_base = (
                            daemon_ref.active_edge_peer_base()
                            if (daemon_ref.config.role == "controller" and not bool(body.get("local_only", False)))
                            else ""
                        )
                        wave = str(body.get("wave") or "all")
                        rep = run_galactic_benchmark(peer_http_base=peer_base, wave=wave)
                        daemon_ref.record_flow(
                            "compute",
                            daemon_ref.config.node_name,
                            daemon_ref.config.peer_name or "local",
                            f"BENCH_V12({wave})",
                            wire_bytes=2048,
                            elapsed_ms=float(rep.get("total_ms", 0.0)),
                            detail=f"{rep.get('ideas_verified')}/{rep.get('ideas_total')} PASS",
                            ok=bool(rep.get("ok")),
                        )
                        gc.collect()
                        self._send_json(200, rep)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/trinity/governor":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        if body.get("policy"):
                            daemon_ref.host_governor.set_policy(str(body["policy"]))
                        if body.get("check_preempt"):
                            ov = body.get("override_metrics")
                            self._send_json(200, daemon_ref.host_governor.check_preempt(override_metrics=ov))
                        else:
                            ov = body.get("override_metrics")
                            self._send_json(200, daemon_ref.host_governor.evaluate_state(override_metrics=ov))
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/vsa/store":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        if isinstance(body.get("items"), list):
                            res = daemon_ref.vsa_memory.store_batch(
                                body["items"], skip_unchanged=body.get("skip_unchanged") is True
                            )
                        else:
                            res = daemon_ref.vsa_memory.store(
                                str(body.get("item_id") or ""),
                                domain=str(body.get("domain") or "global"),
                                text=str(body.get("text") or ""),
                                payload=body.get("payload"),
                                reward=float(body.get("reward", 1.0) or 1.0),
                                vsa_hex=body.get("vsa_hex"),
                            )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/vsa/recall":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        res = daemon_ref.vsa_memory.recall(
                            str(body.get("query_text") or ""),
                            domain=body.get("domain"),
                            top_k=int(body.get("top_k") or 5),
                            min_sim=float(body.get("min_sim") or 0.0),
                            query_vsa_hex=body.get("query_vsa_hex"),
                        )
                        daemon_ref.record_flow(
                            "crypto",
                            daemon_ref.config.node_name,
                            daemon_ref.config.node_name,
                            "VSA_RECALL",
                            wire_bytes=1250,
                            elapsed_ms=float(res.get("elapsed_ms", 0.0)),
                            detail=f"backend={res.get('backend')} n={res.get('scanned')}",
                            ok=bool(res.get("ok")),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/vsa/sync-peer":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        peer_base = str(body.get("peer_base") or daemon_ref.active_edge_peer_base() or "").rstrip("/")
                        if not peer_base:
                            self._send_json(400, {"error": "no_peer_base"})
                            return
                        dom = str(body.get("domain") or "").strip()
                        lim = int(body.get("limit") or 500)
                        since = str(body.get("since") or "").strip() or None
                        t0 = time.perf_counter()
                        sync = daemon_ref.vsa_memory.sync_peer(
                            peer_base, domain=dom or None, limit=lim,
                            bidirectional=bool(body.get("bidirectional", True)),
                            authorize=daemon_ref.authenticate_peer_request,
                            since=since,
                        )
                        pulled, pushed = sync["pulled"], sync["pushed"]
                        peer_total = sync["peer_total"]
                        st_loc = daemon_ref.vsa_memory.stats()
                        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                        daemon_ref.record_flow(
                            "crypto",
                            daemon_ref.config.node_name,
                            daemon_ref.config.peer_name or "peer",
                            "VSA_SYNC",
                            wire_bytes=sync["body_bytes"],
                            elapsed_ms=elapsed_ms,
                            detail=f"pulled={pulled} pushed={pushed} total={st_loc.get('item_count')}",
                            ok=True,
                        )
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "peer_base": peer_base,
                                "pulled": pulled,
                                "pushed": pushed,
                                "local_total": st_loc.get("item_count", 0),
                                "peer_total": peer_total if peer_total is not None else st_loc.get("item_count", 0),
                                "elapsed_ms": elapsed_ms,
                            },
                        )
                    except Exception as exc:
                        self._send_json(502, {"error": str(exc)})
                    return

                if parsed.path == "/api/trinity/kill-switch":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        from_peer = bool(body.get("from_peer", False))
                        if from_peer and isinstance(body.get("crdt"), dict):
                            daemon_ref.trinity.sync_crdt_from_peer(body["crdt"])
                        if body.get("evaluate_auto"):
                            ks = daemon_ref.trinity.evaluate_auto_kill_switch(
                                burn_rate_pct_hr=float(body.get("burn_rate_pct_hr", 0.0)),
                                recent_outputs=int(body.get("recent_outputs", 0)),
                                zero_output_hours=float(body.get("zero_output_hours", 2.0)),
                            )
                        else:
                            ks = daemon_ref.trinity.set_kill_switch(
                                bool(body.get("active", True)),
                                str(body.get("reason") or ""),
                                auto_triggered=bool(body.get("auto_triggered", False)),
                                relay_to_peer=not from_peer,
                            )
                        self._send_json(200, {"ok": True, "kill_switch": ks})
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/overmind/state":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        self._send_json(200, daemon_ref.trinity.sync_crdt_from_peer(body))
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/overmind/pulse":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        from_peer = bool(body.get("from_peer", False))
                        peer_u = "" if (from_peer or not body.get("relay", True)) else daemon_ref.active_edge_peer_base()
                        ev = daemon_ref.overmind.pulse.emit(
                            str(body.get("topic") or "SYSTEM"),
                            str(body.get("source") or "api"),
                            body.get("payload") if isinstance(body.get("payload"), dict) else {},
                            peer_url=peer_u,
                            from_peer=from_peer,
                        )
                        self._send_json(200, {"ok": True, "event": ev})
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/overmind/hippocampus/ingest-tquota":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        tq_url = str(
                            body.get("tquota_admin_url")
                            or getattr(daemon_ref.config, "tquota_admin_url", "http://127.0.0.1:12504")
                        )
                        res = daemon_ref.vsa_memory.ingest_tquota_thought_briefs(
                            tq_url,
                            limit=int(body.get("limit") or 300),
                        )
                        daemon_ref.record_flow(
                            "crypto",
                            "tquota",
                            daemon_ref.config.node_name,
                            "HIPPOCAMPUS_INGEST",
                            wire_bytes=int(res.get("stored_count", 0)) * 1250,
                            elapsed_ms=float(res.get("elapsed_ms", 0.0)),
                            detail=f"fetched={res.get('fetched')} stored={res.get('stored_count')} total={res.get('total_items')}",
                            ok=bool(res.get("ok")),
                        )
                        self._send_json(200 if res.get("ok") else 502, res)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/overmind/hippocampus/capsule":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        doms = body.get("domains") if isinstance(body.get("domains"), list) else None
                        res = daemon_ref.vsa_memory.build_memory_capsule(
                            str(body.get("query_text") or body.get("query") or ""),
                            domains=doms,
                            top_k=int(body.get("top_k") or 4),
                            min_sim=float(body.get("min_sim", 0.502)),
                            max_chars=int(body.get("max_chars") or 900),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/overmind/flight-recorder":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        res = daemon_ref.overmind.flight_recorder.freeze_cassette(
                            str(body.get("reason") or "manual_api"),
                            extra=body.get("extra") if isinstance(body.get("extra"), dict) else None,
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/overmind/dlp-scan":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        if "text" in body:
                            res = daemon_ref.overmind.dlp.scan_text(str(body.get("text") or ""))
                        else:
                            res = daemon_ref.overmind.dlp.scan_payload(body.get("payload", body))
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/overmind/schedule":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        snap = daemon_ref.trinity.snapshot(refresh=False)
                        gov = body.get("win_governor") if isinstance(body.get("win_governor"), dict) else snap.get("governor")
                        cu = body.get("colab_cu") if body.get("colab_cu") is not None else ((snap.get("tquota") or {}).get("colab_remaining_cu") or 0.0)
                        res = daemon_ref.overmind.planner.plan(
                            str(body.get("task_type") or "light_daemon"),
                            stack=body.get("stack") if isinstance(body.get("stack"), list) else None,
                            est_sec=float(body.get("est_sec", 15.0)),
                            win_governor=gov,
                            svhome_free_ram_gb=float(body.get("svhome_free_ram_gb", 5.0)),
                            colab_cu=float(cu),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/midbrain/score":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        res = daemon_ref.overmind.midbrain.score(
                            str(body.get("text") or ""),
                            prev_text=str(body.get("prev_text") or ""),
                            task_id=str(body.get("task_id") or ""),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/midbrain/feedback":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        res = daemon_ref.vsa_memory.record_causal_feedback(
                            list(body.get("item_ids") or []),
                            success=bool(body.get("success", False)),
                            rpe_delta=float(body.get("rpe_delta", 0.0) or 0.0),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/midbrain/distill-pivots":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        res = daemon_ref.vsa_memory.distill_rpe_pivots(limit=int(body.get("limit") or 200))
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/midbrain/probe":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        res = daemon_ref.overmind.midbrain.install_probe(body)
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"error": str(exc)})
                    return

                if parsed.path == "/api/symbiote/blob/put":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        raw_b = base64.b64decode(str(body.get("data_b64") or ""), validate=False)
                        res = daemon_ref.overmind.symbiote.put_blob(
                            raw_b,
                            key=body.get("key"),
                            ttl_sec=int(body.get("ttl_sec") or 900),
                            meta=body.get("meta") if isinstance(body.get("meta"), dict) else None,
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return

                if parsed.path == "/api/symbiote/immortal/register":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        res = daemon_ref.overmind.symbiote.register_immortal(
                            str(body.get("turn_key") or ""),
                            vault_key=str(body.get("vault_key") or ""),
                            step_sig=str(body.get("step_sig") or ""),
                            ttl_sec=int(body.get("ttl_sec") or 900),
                            meta=body.get("meta") if isinstance(body.get("meta"), dict) else None,
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return

                if parsed.path == "/api/symbiote/immortal/complete":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        raw_sse = base64.b64decode(str(body.get("sse_b64") or ""), validate=False)
                        res = daemon_ref.overmind.symbiote.complete_immortal(
                            str(body.get("turn_key") or ""),
                            raw_sse,
                            vault_key=str(body.get("vault_key") or ""),
                            step_sig=str(body.get("step_sig") or ""),
                            detached_harvest=bool(body.get("detached_harvest", True)),
                            cut=str(body.get("cut") or "completed"),
                            model=str(body.get("model") or ""),
                            effort=str(body.get("effort") or ""),
                            ttl_sec=int(body.get("ttl_sec") or 900),
                        )
                        self._send_json(200 if res.get("ok") else 400, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return

                if parsed.path == "/api/symbiote/immortal/lookup":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        res = daemon_ref.overmind.symbiote.lookup_immortal(
                            str(body.get("turn_key") or ""),
                            step_sig=str(body.get("step_sig") or ""),
                            require_detached=bool(body.get("require_detached", False)),
                            include_bytes=bool(body.get("include_bytes", True)),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return

                if parsed.path == "/api/symbiote/prefix/audit":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        res = daemon_ref.overmind.symbiote.audit_prefix(
                            str(body.get("session_id") or "default"),
                            list(body.get("item_digests") or []),
                            account_id=str(body.get("account_id") or ""),
                            tool_outputs=body.get("tool_outputs") if isinstance(body.get("tool_outputs"), list) else None,
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return

                if parsed.path == "/api/symbiote/observe-usage":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        res = daemon_ref.overmind.symbiote.observe_usage(body)
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return

                if parsed.path == "/api/symbiote/precog-verify":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        res = daemon_ref.overmind.symbiote.precog_verify(
                            str(body.get("repo_dir") or ""),
                            changed_files=list(body.get("changed_files") or []),
                            run_fast_tests=bool(body.get("run_fast_tests", False)),
                            timeout_sec=int(body.get("timeout_sec") or 15),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return

                if parsed.path == "/api/symbiote/surgeon/heal":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        res = daemon_ref.overmind.symbiote.heal_codex_rollout_jsonl(
                            str(body.get("session_id") or ""),
                            sessions_dir=body.get("sessions_dir") or None,
                            min_idle_sec=float(body.get("min_idle_sec", 2.0)),
                            dry_run=bool(body.get("dry_run", False)),
                        )
                        status_code = 200 if (res.get("ok") or res.get("skipped")) else (404 if res.get("reason") == "rollout_not_found" else 400)
                        self._send_json(status_code, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return

                if parsed.path == "/api/symbiote/surgeon/fork":
                    try:
                        body = json.loads(self._read_body().decode("utf-8") or "{}")
                        before_line = body.get("before_line")
                        res = daemon_ref.overmind.symbiote.fork_rollout_to_last_clean_checkpoint(
                            str(body.get("session_id") or ""),
                            sessions_dir=body.get("sessions_dir") or None,
                            before_line=int(before_line) if before_line is not None else None,
                            before_call_id=str(body.get("before_call_id") or ""),
                        )
                        status_code = 200 if res.get("ok") else (404 if res.get("reason") == "rollout_not_found" else 400)
                        self._send_json(status_code, res)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                    return

                if parsed.path == "/api/galactic/live-teleport":
                    raw_b = self._read_body()
                    try:
                        body = json.loads(raw_b.decode("utf-8") or "{}")
                    except Exception:
                        self._send_json(400, {"error": "Invalid JSON body"})
                        return
                    try:
                        peer_base = (
                            daemon_ref.active_edge_peer_base()
                            if (daemon_ref.config.role == "controller" and not bool(body.get("local_only", False)))
                            else ""
                        )
                        res = WasmLiveTeleportEngine.run_benchmark(peer_http_base=peer_base)
                        daemon_ref.record_flow(
                            "compute",
                            daemon_ref.config.node_name,
                            (daemon_ref.config.peer_name or "peer") if res.get("resumed_on_peer") else daemon_ref.config.node_name,
                            "WASM_TELEPORT",
                            wire_bytes=int(res.get("checkpoint_wire_bytes", 0)),
                            elapsed_ms=float(res.get("teleport_ms", 0.0)),
                            detail=f"step {res.get('paused_at_step')}/{res.get('total_steps')} peer={res.get('resumed_on_peer')} res={res.get('got_result')}",
                            ok=bool(res.get("ok")),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/galactic/live-frost":
                    raw_b = self._read_body()
                    try:
                        body = json.loads(raw_b.decode("utf-8") or "{}")
                    except Exception:
                        self._send_json(400, {"error": "Invalid JSON body"})
                        return
                    try:
                        peer_base = (
                            daemon_ref.active_edge_peer_base()
                            if (daemon_ref.config.role == "controller" and not bool(body.get("local_only", False)))
                            else ""
                        )
                        res = FrostThreshold2of3.run_benchmark(peer_http_base=peer_base)
                        daemon_ref.record_flow(
                            "crypto",
                            daemon_ref.config.node_name,
                            (daemon_ref.config.peer_name or "peer") if res.get("peer_signed_live") else daemon_ref.config.node_name,
                            "FROST_2OF3",
                            wire_bytes=192,
                            elapsed_ms=float(res.get("elapsed_ms", 0.0)),
                            detail=f"3 pairs OK peer={res.get('peer_signed_live')} tamper_blocked={res.get('tamper_rejected')}",
                            ok=bool(res.get("ok")),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if parsed.path == "/api/galactic/live-chmc":
                    try:
                        res = ActiveMatterCell.run_benchmark()
                        daemon_ref.record_flow(
                            "crypto",
                            daemon_ref.config.node_name,
                            daemon_ref.config.node_name,
                            "CHMC_3STRIKE",
                            wire_bytes=int(res.get("stored_cipher_bytes", 0)),
                            elapsed_ms=float(res.get("elapsed_ms", 0.0)),
                            detail=f"blind={res.get('blind_search_encrypted_ok')} heal={res.get('bit_rot_self_healed_and_unlocked')} shred={res.get('self_shred_after_3_strikes')}",
                            ok=bool(res.get("ok")),
                        )
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                self._send_json(404, {"error": "Not found"})

            def do_DELETE(self) -> None:
                if not self._allow_management_request():
                    return
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/mcp":
                    code, obj, hdrs = daemon_ref.omega_spine.mcp.handle_delete(self.headers)
                    self._send_json(code, obj, extra_headers=hdrs)
                    return
                self._send_json(404, {"error": "Not found"})

            def log_message(self, *_args: object) -> None:
                pass

        address = host_b, int(port_b)
        if standby_http:
            from .http_handoff import ManagedHttpListeners

            self._http_acceptor = ManagedHttpListeners(phantom_readers, startup=startup)
            self._httpd = self._http_acceptor.bind("anchor", _ThreadingControlServer, address, Handler)
        else:
            self._httpd = http_listener(_ThreadingControlServer, address, Handler)
        self.http_addr = self._httpd.server_address[:2]
        if phantom_readers is None:
            self.platform.start()
        else:
            self.platform.start(managed_http=self._http_acceptor)

        if int(self.config.warp_port) >= 0:
            self._warp_srv = WarpServer(
                udp_bind=("0.0.0.0", int(self.config.warp_port)),
                forward_tcp_addr=("127.0.0.1", self.http_addr[1]),
                est_loss=0.02,
            ).start()
            self.config.warp_port = self._warp_srv.udp_addr[1]

        fb_port = 0 if self._ephemeral_mode else int(self.config.phantom_fallback_port)
        egress_port = int(self.platform.egress.addr[1] or 9781) if self.platform is not None else 9781
        rev_fwds: dict[int, int] = {}
        if (not self._ephemeral_mode) and self.config.role == "server":
            rtq = int(getattr(self.config, "phantom_reverse_tquota_port", 12551))
            rhp = int(getattr(self.config, "phantom_reverse_http_port", 9790))
            reg = int(getattr(self.config, "phantom_reverse_egress_port", 9792))
            ragy = int(getattr(self.config, "phantom_reverse_agy_hub_port", 0))
            agy_dst = int(getattr(self.config, "agy_hub_port", 18318))
            if rtq > 0:
                rev_fwds[rtq] = 12500
            if rhp > 0:
                rev_fwds[rhp] = int(self.http_addr[1])
            if reg > 0:
                rev_fwds[reg] = egress_port
            if ragy > 0 and agy_dst > 0:
                rev_fwds[ragy] = agy_dst
        self._phantom_srv = PhantomTunnelServer(
            fallback_port=fb_port,
            allowed_forward_ports=list(self.config.phantom_allowed_ports) + [int(self.http_addr[1]), egress_port],
            reverse_forwards=rev_fwds,
            shared_reverse_listeners=standby_http,
            peer_egress=self.platform.egress.peer_ingress,
            parking=phantom_readers,
        )
        if resume_phantom is not None:
            # Restore before exposing the inherited anchor or admitting new offers.
            from .phantom_parking import restore_session

            record, sockets = resume_phantom
            restore_session(self._phantom_srv, record, sockets, frozen=True)
        self._phantom_srv.start()

        if bool(self.config.phantom_enabled) and self.config.role == "controller" and self.config.peer_ipv4:
            ph_forwards: dict[int, int] = {
                int(self.config.phantom_ssh_port): 22,
                int(self.config.phantom_http_port): int(self.config.peer_dashboard_port),
            }
            tq_port = int(getattr(self.config, "phantom_tquota_port", 0))
            if tq_port > 0:
                ph_forwards[tq_port] = 12500
            eg_port = int(getattr(self.config, "phantom_egress_port", 9791))
            if eg_port > 0:
                ph_forwards[eg_port] = 9781
            agy_fwd = int(getattr(self.config, "phantom_agy_hub_port", 0))
            agy_dst = int(getattr(self.config, "agy_hub_port", 18318))
            if agy_fwd > 0 and agy_dst > 0:
                ph_forwards[agy_fwd] = agy_dst
            self._phantom_client = PhantomTunnelClient(
                peer_http_base=self.peer_http_base(),
                peer_udp_ip=self.config.peer_ipv4,
                peer_egress=self.platform.egress.peer_ingress,
                peer_fallback_port=int(self.config.phantom_fallback_port),
                forwards=ph_forwards,
                local_test_mode=False,
                allowed_reverse_ports=list(
                    getattr(self.config, "phantom_reverse_allowed_ports", [9780, 9781, 12500, 12504, 18318])
                ) + [int(self.http_addr[1]), egress_port],
            ).start_listeners()
            if not self._ephemeral_mode:
                def _auto_phantom() -> None:
                    if self._stop.wait(timeout=1.0) or self._phantom_client is None:
                        return
                    try:
                        res = self._phantom_client.connect()
                        self.store.log_event(
                            "INFO", "PHANTOM", f"Auto-connect mode={res['mode']} RTT={res['direct_rtt_ms']}ms"
                        )
                        self.invalidate_status_cache()
                    except Exception as exc:
                        self.store.log_event("WARN", "PHANTOM", f"Auto-connect failed: {exc}")

                th_ph = threading.Thread(target=_auto_phantom, daemon=True)
                th_ph.start()
                self._threads.append(th_ph)

        if int(self.config.edge_proxy_port) >= 0:
            proxy_peer = self.peer_http_base()
            self._local_edge_proxy = LocalEdgeProxy(
                listen_host="127.0.0.1",
                listen_port=int(self.config.edge_proxy_port),
                peer_http_base=proxy_peer,
                targets=self.config.edge_targets,
                telepathy_store=self.telepathy_store,
                peer_http_resolver=self.active_edge_peer_base,
            ).start()
            self.config.edge_proxy_port = self._local_edge_proxy.addr[1]

        verify_all_claimed()
        if not standby_http:
            t_http = threading.Thread(target=self._httpd.serve_forever, daemon=True)
            t_http.start()
            self._threads.append(t_http)
        t_sched = service_reader_thread(self._scheduler_loop)
        t_sched.start()
        self._threads.append(t_sched)
        self.trinity.refresh_async(ttl_s=0.0)
        gc.collect()
        zw = get_zero_weight_status()
        self.store.log_event(
            "INFO",
            "DAEMON",
            f"v9.0 Started on http://{self.http_addr[0]}:{self.http_addr[1]} | RAM={zw['daemon_ram_mb']}MB | Beam={self.config.beam_port} EdgeProxy={self.config.edge_proxy_port} PhantomFB={self._phantom_srv.fallback_port}",
        )
        return self

    def set_http_accepting(self, accepting: bool) -> None:
        """Enable or pause the HTTP listeners owned by this generation."""
        if self._http_acceptor is None:
            raise RuntimeError("daemon was started without a managed HTTP anchor")
        self._http_acceptor.set_accepting(accepting)

    @contextmanager
    def pause_for_handoff(self):
        """Hold HTTP admission, maintenance and durable jobs during a private ownership decision."""
        from .phantom_parking import TransportBusy

        if self._http_acceptor is None:
            raise RuntimeError("daemon was started without managed HTTP listeners")
        with self._http_acceptor.quiesce() as readers, ExitStack() as holds:
            for lock, activity in ((self._scheduler_lock, "scheduler"), (self._run_lock, "maintenance cycle")):
                if not lock.acquire(blocking=False):
                    raise TransportBusy(f"the {activity} is active")
                holds.callback(lock.release)
            with self.platform.jobs.hold_if_idle():
                try:
                    yield
                finally:
                    if readers.retired:
                        self._stop.set()

    def phantom_status(self) -> dict[str, Any]:
        return {
            "client": self._phantom_client.status() if self._phantom_client is not None else None,
            "server": self._phantom_srv.stats() if self._phantom_srv is not None else None,
        }

    def edge_stats(self) -> dict[str, Any]:
        return {
            "gateway": self.edge_gateway.stats(),
            "local_proxy": self._local_edge_proxy.stats() if self._local_edge_proxy is not None else None,
        }

    def invalidate_status_cache(self) -> None:
        with self._status_cache_lock:
            self._status_cache_ts = 0.0
            self._status_cache_data = None
            self._status_gzip_data = None
            pending = self._status_refresh
            self._status_refresh = None
            if pending is not None:
                pending.set()

    def get_cached_status(self, ttl_s: float = 15.0) -> tuple[dict[str, Any], bytes, str]:
        # An event belongs to exactly one generation. Invalidation can wake a
        # burst immediately, even when a previous reader is blocked on SQLite.
        while True:
            with self._status_cache_lock:
                if self._status_cache_data is not None and time.monotonic() - self._status_cache_ts < ttl_s:
                    return self._status_cache_data
                pending = self._status_refresh
                if pending is None:
                    owner = threading.Event()
                    self._status_refresh = owner
            if pending is not None:
                pending.wait()
                continue

            try:
                payload = self.status_payload()
                raw_json = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                etag = f'"{hashlib.blake2s(raw_json, digest_size=8).hexdigest()}"'
                entry = (payload, raw_json, etag)
                with self._status_cache_lock:
                    if self._status_refresh is owner:
                        self._status_cache_data = entry
                        self._status_cache_ts = time.monotonic()
                        self._status_gzip_data = None
                        return entry
            finally:
                with self._status_cache_lock:
                    if self._status_refresh is owner:
                        self._status_refresh = None
                    owner.set()
            # Invalidated while building. Rejoin the current generation.

    def _gzip_status(self, raw: bytes) -> bytes:
        # Serialize compression only. A slow client, cache hit or invalidation
        # never needs to wait for a socket write or for zlib under the main lock.
        with self._status_gzip_lock:
            with self._status_cache_lock:
                if (self._status_cache_data is not None and self._status_cache_data[1] is raw
                        and self._status_gzip_data is not None):
                    return self._status_gzip_data
            encoded = gzip.compress(raw, compresslevel=5, mtime=0)
            with self._status_cache_lock:
                if self._status_cache_data is not None and self._status_cache_data[1] is raw:
                    self._status_gzip_data = encoded
            return encoded

    def status_payload(self) -> dict[str, Any]:
        return {
            "version": __version__,
            "api_version": "12.0.0",
            "config": self.config.to_dict(),
            "hardware": cpu_caps(),
            "zero_weight": get_zero_weight_status(),
            "telepathy_dicts": self.telepathy_store.list_dicts(),
            "today_daily_done": self.store.has_daily_run_today(),
            "telemetry": self.store.get_dashboard_state(limit=30),
            "cluster": self.store.get_cluster_overview(limit=30),
            "sentinel": self.sentinel.latest_status(),
            "code_search": self.code_search.stats(),
            "edge": self.edge_stats(),
            "holo_backups": list_holo_backups(self.backup_root)[:8],
            "nat_last": self._last_nat_result,
            "phantom": self.phantom_status(),
            "portal": {"count": len(self.drop_portal.list_items())},
        }

    def run_cycle(self, trigger: str = "manual") -> dict[str, Any]:
        with self._run_lock:
            if self._stop.is_set():
                raise RuntimeError("the daemon is stopping")
            res = run_daily_autopilot(
                self.config, self.store, trigger=trigger, ops_dir=self.ops_dir
            )
            self.invalidate_status_cache()
            return res

    def _handle_sentinel_spike(self, alert: dict[str, str]) -> None:
        try:
            sig = f"{alert.get('source', '')}|{alert.get('detail', '')}"
            iid = f"sent_{hashlib.sha256(sig.encode('utf-8', errors='ignore')).hexdigest()[:12]}"
            txt = f"{alert.get('source', '')} {alert.get('detail', '')} -> {alert.get('diagnosis', '')}"
            self.vsa_memory.store(
                iid,
                domain="sentinel_reflex",
                text=txt,
                payload={"resolution_hint": str(alert.get("diagnosis") or ""), "severity": alert.get("severity", "WARN")},
                reward=1.8,
            )
            if str(alert.get("severity") or "").upper() == "CRITICAL":
                self.overmind.flight_recorder.freeze_cassette(
                    f"sentinel_{alert.get('source', 'crit')}",
                    extra={"alert": alert},
                )
        except Exception:
            pass

    def _scheduler_loop(self) -> None:
        with self._scheduler_lock:
            if self._stop.is_set():
                return
            if self.auto_seed_on_empty:
                st = self.store.get_dashboard_state(limit=1)
                if st["total_runs"] == 0 and not self._stop.wait(timeout=1.5):
                    try:
                        self.run_cycle(trigger="startup_seed")
                    except Exception:
                        pass

            is_persistent = not self._ephemeral_mode
            last_sentinel = 0.0
            last_hippocampus = 0.0
            last_wal_check = float("-inf")
            last_vsa_sync_sig: dict[str, tuple[int, str, int, str]] = {}
            if is_persistent:
                from .platform.infra_shield import RssWindow, wal_auto_checkpoint
                self._rss_window = RssWindow()
            if is_persistent and (self.config.role == "server" or self.config.search_roots):
                try:
                    if self.config.search_roots:
                        indexed = self.code_search.index_in_worker(
                            [Path(p) for p in self.config.search_roots],
                            min_interval_s=(3600.0 if self.config.role == "server" else 0.0),
                        )
                        if not indexed["ok"]:
                            self.store.log_event(
                                "WARN", "CODE_SEARCH",
                                f"Startup reindex deferred ({indexed['error']}). Retained {indexed['total_files']} files.",
                            )
                    if self.config.role == "server":
                        self.sentinel.scan(self.config, on_spike_callback=self._handle_sentinel_spike)
                        last_sentinel = time.monotonic()
                    self.invalidate_status_cache()
                except Exception as exc:
                    self.store.log_event("ERROR", "HYPEROS_INIT", str(exc))

        sent_iv = max(60, int(getattr(self.config, "sentinel_interval_s", 300)))
        while not self._stop.wait(timeout=15.0):
            with self._scheduler_lock:
                if self._stop.is_set():
                    return
                try:
                    now_m = time.monotonic()
                    now_hm = datetime.now().astimezone().strftime("%H:%M")
                    if now_hm >= self.config.daily_time and not self.store.has_daily_run_today():
                        self.run_cycle(trigger="daemon_daily")
                    if is_persistent:
                        zw = get_zero_weight_status()
                        self._rss_window.observe(float(zw.get("daemon_ram_mb") or 0),
                                                 float(zw.get("ram_budget_mb") or 80))
                        if now_m - last_wal_check >= 60:
                            last_wal_check = now_m
                            checkpoint = wal_auto_checkpoint(
                                min_wal_bytes=1, trigger_total_bytes=4718592, busy_timeout_ms=0)
                            if not checkpoint["ok"]:
                                self.store.log_event("WARN", "WAL_CHECKPOINT", str(checkpoint["details"])[:1024])
                        ph = self.phantom_status()
                        cli_st = ph.get("client") if isinstance(ph.get("client"), dict) else {}
                        tr_snap = self.trinity.snapshot(refresh=False)
                        self.overmind.flight_recorder.record_sample(
                            {
                                "daemon_ram_mb": zw.get("daemon_ram_mb"),
                                "host_free_ram_gb": zw.get("host_free_ram_gb"),
                                "phantom_mode": cli_st.get("mode", "SERVER" if not cli_st else "DISCONNECTED"),
                                "phantom_rtt_ms": cli_st.get("direct_rtt_ms", 0.0),
                                "tx_bytes": cli_st.get("tx_bytes", 0),
                                "phantom_conns": cli_st.get("active_conns", 0),
                                "tquota_gossip_errors": (tr_snap.get("tquota") or {}).get("gossip_errors", 0),
                                "tquota_burn_pct_hr": (tr_snap.get("kill_switch") or {}).get("quota_burn_rate_pct_hr", 0.0),
                            }
                        )
                        if last_hippocampus == 0.0 or (now_m - last_hippocampus) >= 600.0:
                            last_hippocampus = now_m
                            tq_url = str(getattr(self.config, "tquota_admin_url", "http://127.0.0.1:12504"))
                            try:
                                self.vsa_memory.ingest_tquota_thought_briefs(tq_url, limit=300)
                            except Exception:
                                pass
                            peer_base = self.active_edge_peer_base()
                            _peer_offline = False
                            if peer_base:
                                try:
                                    from .platform.tailnet_presence import known_offline

                                    _peer_offline = known_offline(peer_base)
                                except Exception:
                                    _peer_offline = False
                            if peer_base and not _peer_offline:
                                try:
                                    _http_post_json(
                                        f"{peer_base}/api/overmind/state",
                                        self.overmind.crdt.snapshot(),
                                        timeout_s=1.5,
                                    )
                                except Exception:
                                    pass
                                try:
                                    # Law 1 (Eliminate Before Offload): probe lightweight watermark before
                                    # running a ~5 MB bidirectional VSA_SYNC; skip completely if unchanged.
                                    loc_wm = self.vsa_memory.watermark()
                                    peer_wm: tuple[int, str] | None = None
                                    try:
                                        _pq = urllib.request.Request(f"{peer_base}/api/vsa/stats", method="GET")
                                        self.authenticate_peer_request(_pq)
                                        _popener = direct_opener()
                                        with _popener.open(_pq, timeout=1.5) as _pr:
                                            _pst = json.loads(_pr.read(65536).decode("utf-8", errors="replace"))
                                        if isinstance(_pst, dict) and _pst.get("latest_updated_at"):
                                            peer_wm = (
                                                int(_pst.get("item_count") or 0),
                                                str(_pst.get("latest_updated_at") or ""),
                                            )
                                    except Exception:
                                        peer_wm = None
                                    prev_sig = last_vsa_sync_sig.get(peer_base)
                                    cur_sig = (
                                        (int(loc_wm["item_count"]), str(loc_wm["latest_updated_at"]), peer_wm[0], peer_wm[1])
                                        if peer_wm is not None
                                        else None
                                    )
                                    if cur_sig is not None and prev_sig == cur_sig:
                                        pass  # Zero changes on both nodes — skip redundant 5 MB sync!
                                    else:
                                        sync_payload: dict[str, Any] = {"peer_base": peer_base, "bidirectional": True}
                                        if prev_sig is not None and peer_wm is not None:
                                            # Delta sync using earlier of last-synced local/peer timestamps
                                            sync_since = min(prev_sig[1], prev_sig[3])
                                            if sync_since:
                                                sync_payload["since"] = sync_since
                                        with urllib.request.urlopen(
                                            urllib.request.Request(
                                                f"http://127.0.0.1:{self.http_addr[1]}/api/vsa/sync-peer",
                                                data=json.dumps(sync_payload).encode("utf-8"),
                                                headers={"Content-Type": "application/json"},
                                                method="POST",
                                            ),
                                            timeout=4.0,
                                        ) as _sr:
                                            _sr.read(64)
                                        post_wm = self.vsa_memory.watermark()
                                        if peer_wm is not None:
                                            last_vsa_sync_sig[peer_base] = (
                                                int(post_wm["item_count"]),
                                                str(post_wm["latest_updated_at"]),
                                                max(peer_wm[0], int(post_wm["item_count"])),
                                                max(peer_wm[1], str(post_wm["latest_updated_at"])),
                                            )
                                except Exception:
                                    pass
                            if os.name != "nt":
                                self._trim_daemon_memory(aggressive=False, omega_spine=self._omega_spine)
                            try:
                                self.platform.mycelium.harvest_arp_macs()
                            except Exception:
                                pass
                        # The Windows black-box sampler owns automatic trims.
                        # Reusing the pre-sync counter here can immediately repeat
                        # a purge that already ran during the sync.
                        if os.name != "nt":
                            _eff_ram = max(
                                float(zw.get("daemon_ram_mb") or 0.0),
                                float(zw.get("daemon_private_mb") or 0.0),
                            )
                            if _eff_ram >= 55.0:
                                self._trim_daemon_memory(aggressive=(_eff_ram >= 65.0), omega_spine=self._omega_spine)
                    if is_persistent and self.config.role == "server":
                        if (now_m - last_sentinel) >= sent_iv:
                            self.sentinel.scan(self.config, on_spike_callback=self._handle_sentinel_spike)
                            last_sentinel = now_m
                            self.invalidate_status_cache()
                        # Leap V: Nocturnal Darwin Dreaming (runs once per night between 02:00 and 05:00 on svhome)
                        # Isolated in an ephemeral subprocess so scanning 23 repos NEVER inflates daemon RSS (Law 7 < 80 MiB).
                        lt = time.localtime()
                        day_key = f"{lt.tm_year}-{lt.tm_yday}"
                        if 2 <= lt.tm_hour < 5 and getattr(self, "_last_darwin_dream_day", "") != day_key:
                            self._last_darwin_dream_day = day_key
                            try:
                                from .platform.zygote_worker import try_zygote_offload

                                if try_zygote_offload("darwin_dream", {}, timeout_s=120.0) is None:
                                    import subprocess
                                    _dream_env = dict(os.environ)
                                    _dream_env["PYTHONMALLOC"] = "malloc"
                                    _dream_cwd = str(Path(__file__).resolve().parents[1])
                                    subprocess.Popen(
                                        [
                                            sys.executable,
                                            "-B",
                                            "-c",
                                            "from chimera_tp.omega_spine.transcendence import NocturnalDarwinDreamer; "
                                            "NocturnalDarwinDreamer().run_dream_cycle()",
                                        ],
                                        cwd=_dream_cwd,
                                        env=_dream_env,
                                        stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL,
                                        start_new_session=(os.name != "nt"),
                                    )
                            except Exception:
                                pass
                except Exception as exc:
                    self.store.log_event("ERROR", "SCHEDULER", str(exc))

    @staticmethod
    def _trim_daemon_memory(*, aggressive: bool = False, omega_spine: Any = None) -> None:
        # Law 2 + Law 7: Trim X-Ray/hook caches + GC + jemalloc MADV_DONTNEED / glibc / Win32 HeapCompact.
        if aggressive and omega_spine is not None:
            try:
                from .platform.zygote_worker import trim_loaded_hooks

                trim_loaded_hooks(omega_spine)
            except Exception:
                pass
        try:
            from .platform.zygote_worker import purge_process_memory

            purge_process_memory(aggressive=aggressive)
            return
        except Exception:
            pass
        try:
            xray_mod = sys.modules.get("chimera_tp.omega_spine.csharp_xray")
            if xray_mod is not None and hasattr(xray_mod, "trim_xray_caches"):
                xray_mod.trim_xray_caches(force=aggressive)
        except Exception:
            pass
        gc.collect()

    def close(self) -> None:
        self._stop.set()
        if self._httpd is not None:
            self._httpd.begin_drain()
        if self._http_acceptor is not None:
            self._http_acceptor.close()
        if self._httpd is not None:
            if self._http_acceptor is None:
                self._httpd.shutdown()
            self._httpd.wait_drain(timeout_s=2.5)
        if self._omega_spine is not None:
            self._omega_spine.close()
        self.platform.close()
        if self._phantom_client is not None:
            self._phantom_client.close()
        if self._phantom_srv is not None:
            self._phantom_srv.close()
        if self._local_edge_proxy is not None:
            self._local_edge_proxy.close()
        self.ghost_pty.close_all()
        if self._httpd is not None:
            self._httpd.server_close()
        for srv in (
            self._warp_srv,
            self._immortal_rx,
            self._query_srv,
            self._rpc_srv,
            self._beam_srv,
        ):
            if srv is not None:
                srv.close()
        self.sentinel.close()
        self.code_search.close()
        self.vsa_memory.close()
        self.store.close()
