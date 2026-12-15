"""PlatformSubstrate: Unified CHIMERA-CONNECT + 4 Core Gateways attached cleanly to ChimeraDaemon."""

from __future__ import annotations

import base64
import collections
import gc
import hashlib
import http.client
import ipaddress
import json
import os
import platform
import re
import socket
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal

from .. import __version__
from ..autopilot import get_zero_weight_status
from ..http_transport import direct_opener
from .autoload import autoload_status
from .colab_cli_bridge import ColabCliBridge
from .discovery import (
    AppRegistry,
    PassivePortScanner,
    _atomic_write_text,
    chimera_home_dir,
    generate_boot_token,
    runtime_beacon_paths,
    write_agents_infra_doc,
)
from .egress_membrane import EgressMembraneProxy
from .evidence import EvidenceLedger
from .flight_recorder import DisklessSecretVault, FlightRecorderBlackBox
from .folded_cavity_rlnc import CristaeFoldedCavityRLNC
from .ghost_bubble import GhostBubbleEngine
from .hybrid_search import HybridPlatformSearch
from .immortal_jobs import ImmortalJobEngine
from .peer_guard import fast_egress_fuse
from .spore import QuarantineGuard, SporeAutopoieticWatcher, SporeEngine
from .pulse_bus import PulseBus
from .browser_grid import SharedBrowserGrid
from .hyper_desk import HyperDeskEngine
from .vault_sql import VaultSqlFabric
from .vgpu_gateway import VgpuParetoGateway
from .zygote_canary import CanaryTwinJudge, ZygoteWorkerPool


_OPERATOR_ONLY_PATHS = frozenset(
    {
        "/v1/evolution/audit",
        "/v1/evolution/scientist/status",
        "/v1/evolution/scientist/receipts",
        "/v1/evolution/scientist/dispatch",
        "/v1/evolution/stability/status",
        "/v1/evolution/stability/dispatch",
        "/v1/egress/cooldowns",
        "/v1/egress/fetch",
    }
)


def _is_trusted_operator_host(raw_host: str, client_ip: str | None = None) -> bool:
    if client_ip is not None and str(client_ip).strip() not in ("127.0.0.1", "::1", "localhost"):
        return False
    raw_h = str(raw_host or "").strip()
    if raw_h:
        norm = (urllib.parse.urlsplit("//" + raw_h).hostname or "").strip().lower().rstrip(".")
    else:
        norm = ""
    if norm in ("127.0.0.1", "localhost", "::1", ""):
        return True
    raw_env = os.environ.get("CHIMERA_OPERATOR_HOSTS", "")
    if not raw_env:
        return False
    allowed = {h.strip().lower().rstrip(".") for h in raw_env.split(",") if h.strip()}
    return norm in allowed


class PlatformSubstrate:
    """Single clean facade exposing /.well-known/chimera.json + /v1/* + :9781 Egress-Membrane."""

    def __init__(self, daemon: Any) -> None:
        self.daemon = daemon
        self.ephemeral = bool(getattr(daemon, "_ephemeral_mode", False))
        self.boot_token = generate_boot_token()
        self.started_at = datetime.now().astimezone().isoformat(timespec="seconds")
        self._boot_mono = time.monotonic()

        reg_path = (
            Path(daemon.ops_dir) / "apps.json"
            if self.ephemeral
            else (chimera_home_dir() / "apps.json")
        )
        self.registry = AppRegistry(reg_path)
        self.port_scanner = PassivePortScanner(cache_ttl_s=10.0)
        self.evidence = EvidenceLedger(ops_dir=Path(daemon.ops_dir))
        self._observe_activity = self.evidence.activity_observer(daemon.config.node_name, synthetic=self.ephemeral)
        self.egress = EgressMembraneProxy(
            listen_host="127.0.0.1",
            listen_port=0 if self.ephemeral else 9781,
            cassettes_dir=Path(daemon.ops_dir) / "cassettes",
            on_flow=daemon.record_flow,
            on_activity=self._observe_activity,
            peer_proxy_resolver=self._resolve_peer_egress_proxy,
            peer_hop_fuse=(None if self.ephemeral else fast_egress_fuse),
        )
        self.pulse = PulseBus(
            node_name=daemon.config.node_name,
            authorize_peer_request=daemon.authenticate_peer_request,
            peer_base_resolver=(
                daemon.active_edge_peer_base
                if (not self.ephemeral and daemon.config.peer_ipv4)
                else None
            ),
            fallback_peer_resolver=(
                daemon.peer_http_base
                if (not self.ephemeral and daemon.config.peer_ipv4)
                else None
            ),
            on_flow=daemon.record_flow,
            on_activity=self._observe_activity,
        )
        self.search = HybridPlatformSearch(
            db_path=Path(daemon.ops_dir) / "platform_search.db",
            vsa_service=getattr(daemon, "vsa_memory", None),
        )
        self.secrets = DisklessSecretVault(boot_token=self.boot_token)
        self.blackbox = FlightRecorderBlackBox(
            out_dir=Path(daemon.ops_dir) / "blackbox",
            sample_fn=self._sample_frame,
            on_activity=self._observe_activity,
            max_frames=240,
            interval_s=1.0,
        )
        self.colab = ColabCliBridge(
            state_dir=Path(daemon.ops_dir) / "colab",
            on_activity=self.evidence.activity_observer("colab", synthetic=self.ephemeral),
            peer_base_resolver=(
                daemon.active_edge_peer_base
                if (not self.ephemeral and daemon.config.peer_ipv4)
                else None
            ),
        )
        self.vgpu = VgpuParetoGateway(
            node_name=daemon.config.node_name,
            role=daemon.config.role,
            host_governor=getattr(daemon, "host_governor", None),
            peer_base_resolver=(
                daemon.active_edge_peer_base
                if (not self.ephemeral and daemon.config.peer_ipv4)
                else None
            ),
            on_flow=daemon.record_flow,
            colab_bridge=self.colab,
        )
        self.jobs = ImmortalJobEngine(db_path=Path(daemon.ops_dir) / "immortal_jobs.db")
        self.browser = SharedBrowserGrid(cdp_port=0 if self.ephemeral else 9785, idle_shutdown_s=120.0)
        self.zygote = ZygoteWorkerPool()
        self.canary = CanaryTwinJudge()
        self.vault_sql = VaultSqlFabric(
            replica_dir=Path(daemon.ops_dir) / "vault_sql",
            peer_base_resolver=(
                daemon.active_edge_peer_base
                if (not self.ephemeral and daemon.config.peer_ipv4)
                else None
            ),
        )
        self.ghost = GhostBubbleEngine(work_root=Path(daemon.ops_dir) / "ghost_bubbles")
        self.hyper_desk = HyperDeskEngine(
            on_activity=self._observe_activity,
            ops_dir=Path(daemon.ops_dir),
            host_governor=getattr(daemon, "host_governor", None),
            pulse_bus=self.pulse,
            zygote_pool=self.zygote,
            browser_grid=self.browser,
            colab_bridge=self.colab,
            peer_base_resolver=(
                daemon.active_edge_peer_base
                if (not self.ephemeral and daemon.config.peer_ipv4)
                else None
            ),
            on_flow=daemon.record_flow,
        )
        self._engine_lock = threading.RLock()
        self._engines_closed = False
        self._cosmos = None
        self._omega = None
        self._bios = None
        self._exile_handoff = None
        self._telemetry_ring = None
        self._peer_apps_lock = threading.Lock()
        self._peer_apps_ts = float("-inf")
        self._peer_apps_retry = 0.0
        self._peer_apps_refresh: threading.Event | None = None
        self._peer_apps_cache: list[dict[str, Any]] = []
        self._openai_models_lock = threading.Lock()
        self._openai_models_ts: float = 0.0
        self._openai_models_refreshing: bool = False
        self._openai_models_cache: list[dict[str, Any]] = []
        self._openai_model_routes: dict[str, tuple[str, float]] = {}
        self._openai_conduit_lock = threading.Lock()
        self._openai_conduit_stats: dict[str, Any] = {
            "requests_total": 0,
            "streams_total": 0,
            "sse_chunks_in": 0,
            "sse_flushes_out": 0,
            "immortal_detached": 0,
            "immortal_completed": 0,
            "immortal_replays": 0,
            "prefix_audits": 0,
            "prefix_breaks": 0,
            "prefix_tokens_lost_est": 0,
            "precog_taps": 0,
            "precog_hints": 0,
            "turns_tracked": 0,
            "bytes_streamed": 0,
            "default_coalesce_ms": 16,
        }
        self._detached_harvest_sem = threading.Semaphore(4)
        self._turn_ledger: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._fallback_symbiote: Any = None
        # Leave the model registry and turn history cold on control-only nodes.
        self._model_registry = None
        self._stream_warmups = None
        self._turn_history = None
        self._spore = SporeEngine(
            chimera_dir=(Path(daemon.ops_dir) / "chimera_spore_home") if self.ephemeral else None,
            ops_dir=Path(daemon.ops_dir),
        )
        self._spore_watcher = SporeAutopoieticWatcher(
            self._spore,
            auto_discover_defaults=(not self.ephemeral),
        )
        self._trim_tick: int = 0
        self._last_win_trim_tick = 0
        self._private_base_mb = 0.0
        self._pulse_beat: int = 0
        self._unify_check_ts: float = 0.0
        self._unify_active_cache: bool = False
        self._pulse_cache_lock = threading.Lock()
        self._pulse_cache_ts: float = 0.0
        self._pulse_refresh: threading.Event | None = None
        self._pulse_cache_val: dict[str, Any] | None = None
        self._agent_bus: Any = None
        self._prometheus: Any = None
        self._genesis: Any = None
        self._mycelium: Any = None
        self._hyperion: Any = None
        self._ncm: Any = None
        self._frontier: Any = None
        self._silicon_fabric: Any = None
        self._app_harness: Any = None

        self._cart_cfg_path = Path(daemon.ops_dir) / "cartridges.json"
        self._cartridge_enabled: dict[str, bool] = {
            "connect": True,
            "egress_membrane": True,
            "pulse": True,
            "hybrid_search": True,
            "blackbox": True,
            "diskless_secrets": True,
            "vgpu_pareto": True,
            "immortal_jobs": True,
            "browser_grid": True,
            "zygote_canary": True,
            "vault_sql": True,
            "ghost_bubble": True,
            "hyper_desk": True,
            "cosmos_entity": True,
            "omega_entity": True,
            "agent_hyper_bus": True,
            "bios": True,
            "prometheus": True,
            "ncm": True,
            "frontier": True,
        }
        self._load_cartridge_config()
        self._beacon_paths: list[Path] = []

    @property
    def ncm(self) -> Any:
        if self._ncm is None:
            from .ncm.engine import ChimeraNcmEngine, get_default_ncm

            if self.ephemeral:
                self._ncm = ChimeraNcmEngine()
            else:
                self._ncm = get_default_ncm()
        return self._ncm

    @property
    def frontier(self) -> Any:
        if self._frontier is None:
            from .frontier.engine import ChimeraFrontierEngine, get_default_frontier

            state_path = Path(self.daemon.ops_dir) / "frontier_activation.json"
            if self.ephemeral:
                self._frontier = ChimeraFrontierEngine(state_path=state_path)
            else:
                self._frontier = get_default_frontier(state_path=state_path)
        return self._frontier

    @property
    def _dna(self) -> Any:
        with self._engine_lock:
            if self._engines_closed:
                raise RuntimeError("substrate_closed")
            if self._model_registry is None:
                from .ct_scanner import ModelDnaRegistry

                path = Path(self.daemon.ops_dir) / "model_dna.json" if self.ephemeral else None
                self._model_registry = ModelDnaRegistry(path=path)
            return self._model_registry

    @property
    def _turn_tm(self) -> Any:
        with self._engine_lock:
            if self._engines_closed:
                raise RuntimeError("substrate_closed")
            if self._turn_history is None:
                from .precog_conduit import TurnTimeMachine

                root = Path(self.daemon.ops_dir) / "timemachine" if self.ephemeral else None
                self._turn_history = TurnTimeMachine(state_dir=root)
            return self._turn_history

    @property
    def _precog_pool(self) -> Any:
        with self._engine_lock:
            if self._engines_closed:
                raise RuntimeError("substrate_closed")
            if self._stream_warmups is None:
                from .precog_conduit import PrecogWarmupPool

                self._stream_warmups = PrecogWarmupPool(
                    egress_getter=lambda: self.egress,
                    pulse_getter=lambda: self.pulse,
                    allowed_roots_getter=(
                        (lambda: self.daemon._allowed_roots())
                        if hasattr(self.daemon, "_allowed_roots") else None
                    ),
                )
            return self._stream_warmups

    @property
    def genesis(self):
        with self._engine_lock:
            if self._engines_closed:
                raise RuntimeError("substrate_closed")
            if self._genesis is None:
                from .genesis.service import Genesis

                root = self.mycelium.chimera_dir / "genesis"
                host = self.daemon.http_addr[0]
                discovery_port = None if host in ("127.0.0.1", "::1", "localhost") else lambda: self.daemon.http_addr[1]
                self._genesis = Genesis(root, self.mycelium, lambda: self.hyperion,
                                        discovery_port=discovery_port,
                                        phantom_route_resolver=self._resolve_genesis_phantom_route)
            return self._genesis

    def _resolve_genesis_phantom_route(self, pin: dict[str, Any]) -> str | None:
        """Use a live forward bound to this pin by configuration or explicit topology."""
        if not isinstance(pin, dict) or pin.get("ring") != 1:
            return None
        try:
            pinned = urllib.parse.urlsplit(str(pin.get("url") or "").strip())
            if pinned.scheme != "http" or not pinned.hostname or pinned.username is not None:
                return None
            cfg = self.daemon.config
            peer_port = int(getattr(cfg, "peer_dashboard_port", 0) or 0)
            if peer_port <= 0 or (80 if pinned.port is None else pinned.port) != peer_port:
                return None
            configured_hosts = {
                str(host).strip().lower().strip("[]")
                for host in (getattr(cfg, "peer_ipv4", ""), getattr(cfg, "peer_ipv6", ""))
                if str(host or "").strip()
            }
            peer_name = getattr(cfg, "peer_name", "")
            if configured_hosts and peer_name and self._mycelium is not None:
                for peer in self._mycelium.list_peers():
                    if peer.get("name") == peer_name:
                        configured_hosts.update(str(peer[k]).strip().lower().strip("[]")
                                                for k in ("lan_ip", "tailscale_ip") if peer.get(k))
            ph_cli = getattr(self.daemon, "_phantom_client", None)
            ph_srv = getattr(self.daemon, "_phantom_srv", None)
            if ph_cli is None and ph_srv is None:
                return None
            own_port = int(self.daemon.http_addr[1]) if getattr(self.daemon, "http_addr", None) else 0
            direct = str(self.daemon.peer_http_base() or "").strip().rstrip("/")
            active = str(self.daemon.active_edge_peer_base() or "").strip().rstrip("/")
            if not active or active == direct:
                return None
            port = urllib.parse.urlsplit(active).port
            if not port or port == own_port or active not in (f"http://127.0.0.1:{port}", f"http://[::1]:{port}"):
                return None
            if ph_cli is not None and pinned.hostname in configured_hosts:
                st = ph_cli.status()
                listeners = st.get("listeners") or {}
                if (st.get("connected") is True and st.get("mode") == "PHANTOM_5MS_DIRECT"
                        and int(listeners.get(peer_port) or listeners.get(str(peer_port)) or 0) == port):
                    return active
            if ph_srv is not None:
                st = ph_srv.stats()
                listeners = st.get("reverse_listeners") or {}
                if (not any(s.get("punched") and float(s.get("age_s", 0.0)) <= 60.0
                            for s in (st.get("sessions") or []))
                        or int(listeners.get(peer_port) or listeners.get(str(peer_port)) or 0) != port):
                    return None
                peers = []
                if self._mycelium is not None:
                    peers = self._mycelium.list_peers()
                elif not getattr(self, "ephemeral", False):
                    from .discovery import chimera_home_dir
                    topology = chimera_home_dir() / "topology.json"
                    if topology.is_file():
                        peers = json.loads(topology.read_text(encoding="utf-8")).get("peers", {}).values()
                # A reverse listener is shared. Never offer it to every personal
                # pin just because some session succeeded in punching through.
                owners = [p for p in peers if active in (p.get("endpoints") or [])]
                if owners:
                    if len(owners) != 1:
                        return None
                    owner = owners[0]
                    hosts = {str(owner.get(k) or "").lower() for k in ("lan_ip", "tailscale_ip")}
                    hosts.update(urllib.parse.urlsplit(url).hostname for url in owner["endpoints"]
                                 if url != active)
                    return active if pinned.hostname in hosts else None
                if pinned.hostname in configured_hosts:
                    return active
        except (AttributeError, IndexError, OSError, RuntimeError, TypeError, ValueError):
            pass
        return None

    def _admit_operator_route(self, headers: Any, client_ip: str | None) -> tuple[int, dict[str, Any]] | None:
        def loopback_ip(value: str) -> bool:
            try:
                addr = ipaddress.ip_address(value)
            except ValueError:
                return False
            mapped = getattr(addr, "ipv4_mapped", None)
            return addr.is_loopback or (mapped is not None and mapped.is_loopback)

        def denied(code: str) -> tuple[int, dict[str, Any]]:
            return 403, {"ok": False, "error": code}

        if not isinstance(client_ip, str) or not loopback_ip(client_ip):
            return denied("local_operator_required")
        hdr_ci: dict[str, str] = {}
        for key, value in (headers.items() if headers is not None else ()):
            name = str(key).lower()
            if name in hdr_ci and name in ("host", "origin"):
                return denied("untrusted_host" if name == "host" else "cross_origin_denied")
            hdr_ci[name] = str(value)
        if {"x-forwarded-host", "x-forwarded-for", "forwarded", "x-chimera-vhost-hop"} & hdr_ci.keys():
            return denied("forwarded_request_denied")

        raw_host = hdr_ci.get("host", "").strip()
        if (not raw_host or not raw_host.isascii() or raw_host.endswith(":")
                or any(ord(c) <= 32 or ord(c) == 127 or c in "/\\?#," for c in raw_host)):
            return denied("untrusted_host")
        try:
            target = urllib.parse.urlsplit("//" + raw_host)
            host_name = (target.hostname or "").lower().rstrip(".")
            if not host_name or target.username is not None or target.port == 0:
                return denied("untrusted_host")
        except ValueError:
            return denied("untrusted_host")
        if host_name == "chimera.local" or host_name.endswith(".chimera.local"):
            return denied("virtual_host_denied")
        if host_name != "localhost" and not loopback_ip(host_name) and not _is_trusted_operator_host(raw_host):
            return denied("untrusted_host")

        if "origin" in hdr_ci:
            try:
                origin = urllib.parse.urlsplit(hdr_ci["origin"])
                if (origin.scheme not in ("http", "https") or origin.netloc.lower() != target.netloc.lower()
                        or origin.path or origin.query or origin.fragment):
                    return denied("cross_origin_denied")
            except ValueError:
                return denied("cross_origin_denied")
        return None

    def _cooperative_egress_allowlist(self) -> list[str]:
        raw = (os.environ.get("CHIMERA_COOPERATIVE_EGRESS_ALLOWLIST")
               or getattr(self.daemon.config, "cooperative_allowlist", None))
        if isinstance(raw, str):
            raw = raw.split(",")
        try:
            return [host.strip() for host in (raw or ()) if isinstance(host, str) and host.strip()]
        except TypeError:
            return []

    def _genesis_request(self, method, path, body):
        from .genesis import Rejected
        try:
            result = self.genesis.dispatch(method, path, body)
            return (422 if result.get("ok") is False else 200), result
        except Rejected as exc:
            return exc.status, {"ok": False, "error": str(exc)}
        except ImportError:
            return 503, {"ok": False, "error": "install_chimera_tp_genesis_extra"}
        except (KeyError, TypeError, ValueError, OverflowError):
            return 400, {"ok": False, "error": "invalid_genesis_message"}

    @property
    def mycelium(self) -> Any:
        if self._mycelium is None:
            from .mycelium_mesh import MyceliumMeshEngine, get_mycelium_mesh

            if self.ephemeral:
                self._mycelium = MyceliumMeshEngine(
                    chimera_dir=Path(self.daemon.ops_dir) / "mycelium",
                    node_name=str(getattr(self.daemon.config, "node_name", "") or "chimera-ephemeral"),
                )
            else:
                self._mycelium = get_mycelium_mesh()
        return self._mycelium

    @property
    def hyperion(self) -> Any:
        if self._hyperion is None:
            from .hyperion_mesh import HyperionEvolutionEngine, get_hyperion_engine

            if self.ephemeral:
                self._hyperion = HyperionEvolutionEngine(
                    mesh=self.mycelium,
                    chimera_dir=self.mycelium.chimera_dir,
                )
            else:
                self._hyperion = get_hyperion_engine()
        return self._hyperion

    @property
    def prometheus(self) -> Any:
        if self._prometheus is None:
            from .prometheus import ChimeraPrometheusCore, get_prometheus_core

            if self.ephemeral:
                self._prometheus = ChimeraPrometheusCore(
                    data_dir=Path(self.daemon.ops_dir) / "prometheus",
                    ephemeral=True,
                )
            else:
                self._prometheus = get_prometheus_core()
        return self._prometheus

    @property
    def app_harness(self) -> Any:
        inst = getattr(self, "_app_harness", None)
        if inst is None:
            from .app_harness import UniversalAppHarnessEngine

            def _rep_sink(gid: str, desc: str, meta: dict[str, Any]) -> Any:
                return self.kioxia_organ.gene_bank.record_fossil(
                    genome_id=gid,
                    genome={"kind": "app_harness_failure", **meta},
                    fitness=0.0,
                    outcome="failed",
                    summary=desc,
                    metrics=meta,
                )

            def _idx_sink(items: list[dict[str, Any]]) -> Any:
                return self.kioxia_organ.neocortex.write_slab(items, slab_tag="app_harness")

            inst = UniversalAppHarnessEngine(
                Path(self.daemon.ops_dir) / "app_harness",
                repeller_sink=_rep_sink,
                kioxia_index_sink=_idx_sink,
                mycelium_ref=self.mycelium,
            )
            self._app_harness = inst
        return inst

    @property
    def chrono_memory(self) -> Any:
        inst = getattr(self, "_chrono_memory", None)
        if inst is None:
            from ..omega_spine.mnemosyne_cortex import MnemosyneCortex, get_mnemosyne_cortex

            if self.ephemeral:
                cortex = MnemosyneCortex(db_path=Path(self.daemon.ops_dir) / "mnemosyne.sqlite", ephemeral=True)
            else:
                cortex = get_mnemosyne_cortex()
            cg = cortex.chrono

            def _k_idx(items: list[dict[str, Any]]) -> Any:
                return self.kioxia_organ.neocortex.write_slab(items, slab_tag="chrono_memory")

            def _k_rec(query: str, **kw: Any) -> dict[str, Any]:
                return self.kioxia_organ.neocortex.recall(query, **kw)

            cg.attach_sinks(kioxia_index_sink=_k_idx, kioxia_recall_sink=_k_rec, mycelium_ref=self.mycelium)
            self._chrono_memory = cg
            inst = cg
        return inst

    @property
    def kernel_exorcist(self) -> Any:
        inst = getattr(self, "_kernel_exorcist", None)
        if inst is None:
            from .kernel_exorcist import KernelExorcistEngine

            inst = KernelExorcistEngine(
                Path(self.daemon.ops_dir) / "kernel_exorcist",
                mycelium_ref=self.mycelium,
            )
            self._kernel_exorcist = inst
        return inst

    @property
    def host_upgrade_router(self) -> Any:
        inst = getattr(self, "_host_upgrade_router", None)
        if inst is None:
            from .host_upgrade_api import HostUpgradeRouter

            inst = HostUpgradeRouter(self)
            self._host_upgrade_router = inst
        return inst

    @property
    def apex_symbiont(self) -> Any:
        inst = getattr(self, "_apex_symbiont", None)
        if inst is None:
            from .apex_symbiont import ApexSymbiontEngine

            inst = ApexSymbiontEngine(
                Path(self.daemon.ops_dir) / "apex_symbiont",
                mycelium_ref=self.mycelium,
                exorcist_ref=self.kernel_exorcist,
                chrono_ref=self.chrono_memory,
                genesis_ref=self.genesis,
            )
            self._apex_symbiont = inst
        return inst

    @property
    def silicon_fabric(self) -> Any:
        inst = getattr(self, "_silicon_fabric", None)
        if inst is None:
            from .nvdriver_fabric import SiliconNecromancyFabric

            def _mint_repeller(gid: str, desc: str, meta: dict[str, Any]) -> Any:
                return self.kioxia_organ.gene_bank.record_fossil(
                    genome_id=gid,
                    genome={"kind": "bar0_honeypot", **meta},
                    fitness=0.0,
                    outcome="failed",
                    summary=desc,
                    metrics=meta,
                )

            inst = SiliconNecromancyFabric(
                Path(self.daemon.ops_dir) / "silicon_fabric",
                repeller_sink=_mint_repeller,
            )
            self._silicon_fabric = inst
        return inst

    @property
    def kioxia_organ(self) -> Any:
        inst = getattr(self, "_kioxia_organ", None)
        if inst is None:
            from .kioxia_organ import KioxiaPhysicalOrgan, get_shared_kioxia_organ

            if self.ephemeral:
                inst = KioxiaPhysicalOrgan(
                    organ_root=Path(self.daemon.ops_dir) / "kioxia_organ",
                    ssd_share_path=Path(self.daemon.ops_dir) / "sovereign_ssd_share.key",
                    require_usb_block=False,
                )
            else:
                inst = get_shared_kioxia_organ()
            self._kioxia_organ = inst
        return inst

    @property
    def agent_bus(self) -> Any:
        with self._engine_lock:
            if self._engines_closed:
                raise RuntimeError("substrate_closed")
            if self._agent_bus is None:
                from .agent_probe import AgentHyperBus

                self._agent_bus = AgentHyperBus(
                    symbiont_db_path=(Path(self.daemon.ops_dir) / "agent_symbiont.sqlite") if self.ephemeral else None,
                    ephemeral=self.ephemeral,
                )
            return self._agent_bus

    def _load_cartridge_config(self) -> None:
        try:
            if self._cart_cfg_path.is_file():
                d = json.loads(self._cart_cfg_path.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    for k, v in d.items():
                        if k in self._cartridge_enabled and k != "connect":
                            self._cartridge_enabled[k] = bool(v)
        except Exception:
            pass

    def set_cartridge(self, name: str, enabled: bool) -> dict[str, Any]:
        if name not in self._cartridge_enabled:
            raise ValueError(f"Unknown cartridge: {name}")
        if name == "connect" and not enabled:
            raise ValueError("Core 'connect' cartridge cannot be disabled")
        self._cartridge_enabled[name] = bool(enabled)
        _atomic_write_text(self._cart_cfg_path, json.dumps(self._cartridge_enabled, indent=2))
        if name == "browser_grid" and not enabled:
            self.browser.close()
        if name == "hyper_desk":
            if enabled:
                self.hyper_desk.start_autonomic()
            else:
                self.hyper_desk.stop_autonomic(restore_defaults=True)
        self.write_beacons()
        try:
            self.daemon.record_flow(
                "compute",
                "cortex-ui",
                name,
                "CARTRIDGE_TOGGLE",
                detail=f"enabled={bool(enabled)}",
                ok=True,
            )
        except Exception:
            pass
        return {"ok": True, "cartridge": name, "enabled": bool(enabled), "cartridges": dict(self._cartridge_enabled)}

    def enable_all_cartridges(self) -> dict[str, Any]:
        previously_disabled = [k for k, v in self._cartridge_enabled.items() if not v]
        for k in list(self._cartridge_enabled.keys()):
            self._cartridge_enabled[k] = True
        _atomic_write_text(self._cart_cfg_path, json.dumps(self._cartridge_enabled, indent=2))
        if "hyper_desk" in previously_disabled:
            try:
                self.hyper_desk.start_autonomic()
            except Exception:
                pass
        self.write_beacons()
        try:
            self.daemon.record_flow(
                "compute",
                "cortex-ui",
                "all_cartridges",
                "CARTRIDGE_ENABLE_ALL",
                detail=f"enabled={len(self._cartridge_enabled)} previously_disabled={len(previously_disabled)}",
                ok=True,
            )
        except Exception:
            pass
        return {
            "ok": True,
            "enabled_count": len(self._cartridge_enabled),
            "total_cartridges": len(self._cartridge_enabled),
            "previously_disabled": previously_disabled,
            "cartridges": dict(self._cartridge_enabled),
        }

    def _trim_memory_if_needed(self, ram_mb: float, *, private_mb: float = 0.0) -> None:
        """Sample once per black-box tick. Keep Windows commit separate from RSS."""
        self._trim_tick += 1
        windows = os.name == "nt"
        if windows:
            # EmptyWorkingSet can make RSS tiny without lowering private commit.
            # Reclaim caches on the first crossing and each additional 8 MiB
            # of growth. A flat allocation is not fresh pressure every 3 s.
            base = getattr(self, "_private_base_mb", 0.0)
            if 0 < private_mb < 68.0:
                base = 0.0
            elif private_mb > 0:
                base = min(base, private_mb)
            self._private_base_mb = base
            growth = private_mb >= 68.0 and private_mb - base >= 8.0
            if ram_mb < 74.0:
                self._high_rss_streak = 0
            if ram_mb < 60.0 and not growth:
                return
            interval = 3 if ram_mb >= 74.0 or growth else 15
            if self._trim_tick - getattr(self, "_last_win_trim_tick", 0) < interval:
                return
            self._last_win_trim_tick = self._trim_tick
            aggressive = growth or ram_mb >= 68.0
        else:
            # Retain the Linux allocator cadence and emergency restart guard.
            effective_mb = max(ram_mb, private_mb)
            if effective_mb < 74.0:
                self._high_rss_streak = 0
            interval = 30 if effective_mb < 60.0 else (15 if effective_mb < 74.0 else 3)
            if self._trim_tick % interval:
                return
            aggressive = effective_mb >= 68.0
        if windows and aggressive:
            # The dashboard used to run a second, independent purge loop.
            # Trim only hooks already loaded by a real request.
            spine = getattr(getattr(self, "daemon", None), "_omega_spine", None)
            if spine is not None:
                try:
                    from .zygote_worker import trim_loaded_hooks

                    trim_loaded_hooks(spine)
                except Exception:
                    pass
        try:
            from .zygote_worker import purge_process_memory

            if windows:
                res = purge_process_memory(aggressive=aggressive, maintenance=True)
                if private_mb > 0:
                    self._private_base_mb = float(res.get("private_after_mib") or private_mb)
            else:
                res = purge_process_memory(aggressive=aggressive)
            after_mb = float(res.get("after_mib") or ram_mb)
        except Exception:
            after_mb = ram_mb
            try:
                gc.collect(1 if windows else 2)
            except Exception:
                pass

        # Law-6 Auto-Rollback guard: if Frontier is loaded and RSS >= 78.0 MiB, revert activation to shadow.
        if self._frontier is not None and after_mb >= 78.0:
            try:
                guard = self._frontier.check_law6_rss_guard(rss_mib=after_mb)
                if guard.get("rolled_back"):
                    self.daemon.store.log_event(
                        "WARN",
                        "FRONTIER_LAW6_ROLLBACK",
                        f"Auto-rolled back Frontier activation from {guard.get('previous_mode')} to shadow at {after_mb:.1f} MiB",
                    )
            except Exception:
                pass

        # Autonomous Self-Healing Molt (emergency leak fuse ONLY):
        # Never crash-loop on normal loaded-module working sets (~90-115 MiB on Linux Python 3.14),
        # never restart within the first 30 min of uptime, and never kill active MCP/HTTP turns.
        try:
            _molt_rss_mib = float(os.environ.get("CHIMERA_MOLT_RSS_MIB", "124.0") or "124.0")
        except ValueError:
            _molt_rss_mib = 124.0
        try:
            _molt_min_uptime_s = float(os.environ.get("CHIMERA_MOLT_MIN_UPTIME_S", "1800.0") or "1800.0")
        except ValueError:
            _molt_min_uptime_s = 1800.0
        if not self.ephemeral and after_mb >= _molt_rss_mib and os.name == "posix" and os.environ.get("INVOCATION_ID"):
            streak = int(getattr(self, "_high_rss_streak", 0)) + 1
            self._high_rss_streak = streak
            uptime_s = time.monotonic() - float(getattr(self, "_boot_mono", 0.0) or 0.0)
            _busy = False
            try:
                _httpd = getattr(self.daemon, "_httpd", None)
                if _httpd is not None and hasattr(_httpd, "shield_stats"):
                    _st = _httpd.shield_stats() or {}
                    if int(_st.get("inflight") or 0) > 1:
                        _busy = True
                _mcp = getattr(self, "_omega_mcp", None)
                if _mcp is not None and len(getattr(_mcp, "_sessions", {}) or {}) > 0:
                    _busy = True
            except Exception:
                pass
            if streak >= 10 and uptime_s >= _molt_min_uptime_s and not _busy:
                self._high_rss_streak = 0
                try:
                    self.daemon.store.log_event(
                        "WARN",
                        "IMMORTAL_MOLT",
                        f"Auto-molt triggered: RSS persisted at {after_mb:.1f} MiB (>={_molt_rss_mib:.0f} MiB) after 10 aggressive purges (uptime={int(uptime_s)}s)",
                    )
                except Exception:
                    pass
                try:
                    import signal as _sig

                    os.kill(os.getpid(), _sig.SIGTERM)
                except Exception:
                    pass
        else:
            self._high_rss_streak = 0

    def _scan_coroner(self) -> Any:
        return self._agent_bus.symbiont.coroner.scan(auto_seed_immune=True)

    def _sample_frame(self) -> dict[str, Any]:
        zw = get_zero_weight_status()
        ram_mb = float(zw.get("daemon_ram_mb", 0.0))
        priv_mb = float(zw.get("daemon_private_mb", 0.0))
        self._trim_memory_if_needed(ram_mb, private_mb=priv_mb)
        if not self.ephemeral:
            try:
                coroner_cb = None
                if self._agent_bus is not None and hasattr(self._agent_bus, "symbiont"):
                    coroner_cb = self._scan_coroner
                self._spore_watcher.tick_if_due(
                    coroner_fn=coroner_cb,
                    node_name=str(self.daemon.config.node_name),
                    pulse_fn=lambda topic, payload: self.pulse.publish(topic, payload, app="spore-watcher", relay=False),
                )
            except Exception:
                pass
        eg = self.egress.stats()
        return {
            "ram_mb": ram_mb,
            "apps_online": sum(1 for a in self.registry.list_apps() if a.get("online")),
            "egress_reqs": eg.get("requests_total", 0),
            "egress_hit_pct": eg.get("hit_rate_pct", 0.0),
            "pulse_seq": self.pulse.stats().get("latest_seq", 0),
        }

    def _seed_startup_evidence(self) -> None:
        """Seed only honest startup self-check evidence; leave unprobed cartridges unverified."""
        node = str(self.daemon.config.node_name)
        if int(self.daemon.http_addr[1]) > 0:
            self.evidence.record(
                "connect",
                execution_node=node,
                fallback_mode=None,
                ttl_s=300.0,
                verified=True,
                metrics={"anchor_port": int(self.daemon.http_addr[1]), "startup_self_check": True},
            )
        if self._cartridge_enabled.get("egress_membrane", True) and int(self.egress.addr[1]) > 0:
            self.evidence.record(
                "egress_membrane",
                execution_node=node,
                fallback_mode=None,
                ttl_s=300.0,
                verified=True,
                metrics={"listen_port": int(self.egress.addr[1]), "startup_self_check": True},
            )

    def start(self, *, managed_http=None) -> "PlatformSubstrate":
        origins = getattr(self.daemon.config, "phantom_peer_egress_origins", None)
        scope = None
        if origins is not None:
            from .peer_egress_scope import PeerEgressScope

            scope = PeerEgressScope(origins, self.daemon.http_addr[1])
        self.egress.start(peer_scope=scope, managed_http=managed_http)
        self.colab.start_autonomous(ephemeral=self.ephemeral)
        if not self.ephemeral:
            self.blackbox.start()
            if self._cartridge_enabled.get("hyper_desk", True) and self.hyper_desk._autonomic_policy.get("enabled", True):
                self.hyper_desk.start_autonomic()
            try:
                noo = self.agent_bus.symbiont.noosphere
                peer_getter = self.daemon.active_edge_peer_base
                peer_auth = self.daemon.authenticate_peer_request
                noo.attach_peer_transport(
                    peer_base_getter=peer_getter,
                    peer_auth_fn=peer_auth,
                )
                if hasattr(self.agent_bus.probe, "attach_peer_transport"):
                    self.agent_bus.probe.attach_peer_transport(
                        peer_base_getter=peer_getter,
                        peer_auth_fn=peer_auth,
                    )
                if hasattr(noo, "attach_bios"):
                    noo.attach_bios(lambda: self._bios)
                noo.start_autonomic_pulse()
            except Exception:
                pass
        else:
            self.blackbox.record_once()
        self._seed_startup_evidence()
        # Restore membership even when the dashboard is closed.
        genesis_home = (Path(self.daemon.ops_dir) / "mycelium" if self.ephemeral else
                        Path(os.environ.get("CHIMERA_HOME") or chimera_home_dir()).expanduser())
        if (genesis_home / "genesis" / "authority.sqlite3").is_file():
            self._genesis_request("GET", "/v1/genesis/status", {})
        self.write_beacons()
        return self

    @property
    def cosmos(self):
        with self._engine_lock:
            if self._engines_closed:
                raise RuntimeError("substrate_closed")
            if self._cosmos is None:
                from .cosmos_entity import CosmosEntityEngine
                self._cosmos = CosmosEntityEngine(
                    ops_dir=Path(self.daemon.ops_dir), node_name=self.daemon.config.node_name,
                    role=self.daemon.config.role, substrate=self)
            return self._cosmos

    @property
    def omega(self):
        with self._engine_lock:
            if self._engines_closed:
                raise RuntimeError("substrate_closed")
            if self._omega is None:
                from .omega_entity import OmegaEntityEngine
                self._omega = OmegaEntityEngine(ops_dir=Path(self.daemon.ops_dir), substrate=self)
            return self._omega

    @property
    def bios(self):
        with self._engine_lock:
            if self._engines_closed:
                raise RuntimeError("substrate_closed")
            if self._bios is None:
                from .bios.organism import ChimeraBiosOrganism

                self._bios = ChimeraBiosOrganism(
                    ops_dir=Path(self.daemon.ops_dir) / "bios",
                    repo_root=Path(__file__).resolve().parents[2],
                    node_name=str(self.daemon.config.node_name),
                    nixl_ring_path=(
                        (Path(self.daemon.ops_dir) / "bios" / "chimera_nixl_ring.bin")
                        if self.ephemeral
                        else None
                    ),
                    ephemeral=self.ephemeral,
                )
            return self._bios

    @property
    def exile_handoff(self):
        with self._engine_lock:
            if self._engines_closed:
                raise RuntimeError("substrate_closed")
            if self._exile_handoff is None:
                from . import build_queue
                from .exile_handoff import CheckpointedExileCoordinator
                self._exile_handoff = CheckpointedExileCoordinator(
                    jobs=self.jobs, cas=self.cosmos.zero_env, pulse=self.pulse,
                    governor=getattr(self.daemon, "host_governor", None), exile=self.hyper_desk.exile,
                    evidence=self.evidence, node_name=self.daemon.config.node_name,
                    queue_dir=None if self.ephemeral else build_queue.outgoing(),
                    remote_target=str(getattr(self.daemon.config, "peer_name", "") or "svhome"))
            return self._exile_handoff

    def close(self) -> None:
        with self._engine_lock:
            self._engines_closed = True
            warmups = self._stream_warmups
        if warmups is not None:
            warmups.close()
        self.blackbox.close()
        self.egress.close()
        self.search.close()
        self.jobs.close()
        self.browser.close()
        self.zygote.close()
        self.ghost.close()
        self.hyper_desk.close()
        with self._engine_lock:
            if self._genesis is not None:
                self._genesis.close()
            if self._cosmos is not None:
                self._cosmos.close()
            if self._omega is not None:
                self._omega.close()
            if self._bios is not None:
                self._bios.close()
            for opt_eng in (self._prometheus, self._ncm, self._frontier):
                if opt_eng is not None and hasattr(opt_eng, "close"):
                    try:
                        opt_eng.close()
                    except Exception:
                        pass
            bus = getattr(self, "_agent_bus", None) or self.__dict__.get("agent_bus")
            if bus is not None:
                bus.close()
            hu = getattr(self, "_host_upgrade_router", None)
            if hu is not None:
                hu.close()
            if self._telemetry_ring is not None:
                self._telemetry_ring.close()
                self._telemetry_ring = None
        self.evidence.flush_traffic()
        self.colab.close()

    def _peer_apps(self) -> list[dict[str, Any]]:
        """Share one bounded discovery request even during an outage."""
        with self._peer_apps_lock:
            now = time.monotonic()
            # Keep at most two missed 10-second refreshes. The local
            # registry remains authoritative if the peer stays unavailable.
            if now - self._peer_apps_ts >= 30.0 and self._peer_apps_cache:
                self._peer_apps_cache = []
            cached = self._peer_apps_cache
            if now - self._peer_apps_ts < 10.0 or now < self._peer_apps_retry:
                return cached
            pending = self._peer_apps_refresh
            if pending is None:
                self._peer_apps_refresh = event = threading.Event()
            elif cached:
                return cached

        if pending is not None:
            pending.wait(1.5)
            with self._peer_apps_lock:
                return self._peer_apps_cache

        found = None
        try:
            base = self.daemon.active_edge_peer_base().rstrip("/")
            if base:
                with direct_opener().open(f"{base}/v1/apps/list?view=registry", timeout=1.5) as response:
                    data = response.read(1048577)
                if len(data) <= 1048576:
                    doc = json.loads(data)
                    apps = doc.get("apps") if isinstance(doc, dict) else None
                    if (isinstance(apps, list) and doc.get("ok", True) is True
                            and all(isinstance(a, dict) and isinstance(a.get("app"), str) for a in apps)):
                        found = apps
        except Exception:
            # A transport error must not invalidate local discovery.
            pass
        finally:
            with self._peer_apps_lock:
                if found is not None:
                    self._peer_apps_cache = found
                    self._peer_apps_ts = time.monotonic()
                else:
                    self._peer_apps_retry = time.monotonic() + 1.0
                self._peer_apps_refresh = None
                event.set()
        return found if found is not None else cached

    def merged_apps(self) -> list[dict[str, Any]]:
        """Merge local app registry with live ONLINE apps from peer node (e.g. svhome radar/tqouta visible on Windows)."""
        local = self.registry.list_apps()
        if self.ephemeral or not self.daemon.config.peer_ipv4:
            return local
        cached = self._peer_apps()
        by_name = {a["app"]: dict(a) for a in local}
        peer_label = self.daemon.config.peer_name or "peer"
        for ra in cached:
            name = ra.get("app")
            if not name:
                continue
            if name in by_name:
                if (not by_name[name].get("online")) and ra.get("online"):
                    by_name[name]["online"] = True
                    by_name[name]["pid"] = ra.get("pid", 0)
                    by_name[name]["attach_mode"] = f"{ra.get('attach_mode', 'peer')}@{peer_label}"
                    by_name[name]["last_seen"] = ra.get("last_seen", "")
            else:
                item = dict(ra)
                item["attach_mode"] = f"{ra.get('attach_mode', 'peer')}@{peer_label}"
                by_name[name] = item
        return [by_name[k] for k in sorted(by_name.keys())]

    @property
    def anchor_url(self) -> str:
        host, port = self.daemon.http_addr
        connect_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
        return f"http://{connect_host}:{port}"

    def capabilities(self) -> dict[str, Any]:
        anchor = self.anchor_url
        eg_stats = self.egress.stats()
        apps = self.registry.list_apps()
        cartridges = {
            "connect": {
                "status": "active",
                "endpoint": f"{anchor}/.well-known/chimera.json",
                "description": "Single-Anchor discovery, app registry, autoload & MCP beacon",
            },
            "egress_membrane": {
                "status": "active" if self._cartridge_enabled["egress_membrane"] else "disabled",
                "endpoint": self.egress.url,
                "hit_rate_pct": eg_stats.get("hit_rate_pct", 0.0),
                "description": "Loopback HTTP/HTTPS proxy with Singleflight, TTL/ETag cache, 429 shield & Wire-Cassette",
            },
            "pulse": {
                "status": "active" if self._cartridge_enabled["pulse"] else "disabled",
                "endpoint": f"{anchor}/v1/pulse",
                "description": "Zero-Redis cross-host Pub/Sub event bus & TTL Shared KV",
            },
            "hybrid_search": {
                "status": "active" if self._cartridge_enabled["hybrid_search"] else "disabled",
                "endpoint": f"{anchor}/v1/search",
                "description": "Namespaced hybrid SQLite FTS5 BM25 + 10,000-bit AVX2 Kanerva VSA search",
            },
            "blackbox": {
                "status": "active" if self._cartridge_enabled["blackbox"] else "disabled",
                "endpoint": f"{anchor}/v1/blackbox/freeze",
                "description": "Zero-disk-write RAM ring-buffer Flight Recorder (60s pre-crash freeze)",
            },
            "diskless_secrets": {
                "status": "active" if self._cartridge_enabled["diskless_secrets"] else "disabled",
                "endpoint": f"{anchor}/v1/secrets/get",
                "description": "In-RAM XOR-masked ephemeral secret vault (0 plaintext bytes on disk)",
            },
            "vgpu_pareto": {
                "status": "active" if self._cartridge_enabled["vgpu_pareto"] else "disabled",
                "endpoint": f"{anchor}/v1/openai/v1/embeddings",
                "gpu_ready": self.vgpu.evaluate_gpu_eligibility()["gpu_ready"],
                "description": "NVIDIA GTX 1650 sharing with HostYieldGovernor auto-yield, Pareto router & OpenAI-compat embeddings",
            },
            "immortal_jobs": {
                "status": "active" if self._cartridge_enabled["immortal_jobs"] else "disabled",
                "endpoint": f"{anchor}/v1/jobs/create",
                "description": "SQLite WAL durable workflow step journal (crash/reboot idempotent resume)",
            },
            "browser_grid": {
                "status": "active" if self._cartridge_enabled["browser_grid"] else "disabled",
                "endpoint": f"{anchor}/v1/browser/session",
                "binary_found": self.browser.binary_found,
                "description": "Zero-RAM lazy shared Chromium CDP multiplexer with zero-media blocking & idle auto-reap",
            },
            "zygote_canary": {
                "status": "active" if self._cartridge_enabled["zygote_canary"] else "disabled",
                "endpoint": f"{anchor}/v1/zygote/exec",
                "mode": self.zygote.status().get("mode", "warm_pool"),
                "description": "Single-threaded Linux pre-fork CoW / Windows warm worker pool + Canary Twin judge",
            },
            "vault_sql": {
                "status": "active" if self._cartridge_enabled["vault_sql"] else "disabled",
                "endpoint": f"{anchor}/v1/vault-sql/query",
                "description": "Single-writer WAL-safe SQLite cross-node replica fabric (<1.4ms local reads)",
            },
            "ghost_bubble": {
                "status": "active" if self._cartridge_enabled["ghost_bubble"] else "disabled",
                "endpoint": f"{anchor}/v1/ghost/run",
                "description": "Unprivileged Copy-on-Write dry-run reality bubble with atomic commit/discard",
            },
            "hyper_desk": {
                "status": "active" if self._cartridge_enabled["hyper_desk"] else "disabled",
                "endpoint": f"{anchor}/v1/hyperdesk/diagnose",
                "description": "v19 Kernel multitasking optimizer: Focus Cryo, Silicon Wall, GTX1650 VRAM-Swap, Hydra Collapse, Orphan Reaper & Sync Dam",
            },
            "cosmos_entity": {
                "status": "active" if self._cartridge_enabled["cosmos_entity"] else "disabled",
                "endpoint": f"{anchor}/v1/cosmos/status",
                "description": "Placement planning, local task checkpoints, content-addressed environments, journal views, policy checks and configuration seeds",
            },
            "omega_entity": {
                "status": "active" if self._cartridge_enabled["omega_entity"] else "disabled",
                "endpoint": f"{anchor}/v1/omega/status",
                "description": "Hardware capability probe, userspace buffer deduplication, memoization, CPU/GPU kernels, topology planning and workspace trials",
            },
            "agent_hyper_bus": {
                "status": "active" if self._cartridge_enabled["agent_hyper_bus"] else "disabled",
                "endpoint": f"{anchor}/v1/agent/xray-batch",
                "description": "Zero-Spawn Organ 3 Agent Hyper-Bus: concurrent 40-op xray-batch, 2-hop AST/JS/Rust callgraph-slice, atomic BLAKE2s commit-verify & Token-Diet compactor",
            },
            "bios": {
                "status": (
                    ("active" if self._bios is not None else "lazy_ready")
                    if self._cartridge_enabled.get("bios", True)
                    else "disabled"
                ),
                "endpoint": f"{anchor}/v1/bios",
                "abi_endpoint": f"{anchor}/v1/bios/abi",
                "sync_endpoint": f"{anchor}/v1/bios/sync",
                "spore_pwa": f"{anchor}/v1/bios/spore",
                "stream_sse": f"{anchor}/v1/bios/stream",
                "nixl_endocrine_offset": 32,
                "nixl_endocrine_bytes": 32,
                "lazy_loaded": self._bios is None,
                "organs_count": 10,
                "description": "CHIMERA-BIOS 10-organ living physiology, immunity, cognition & Open Ecosystem Soul (0 B boot RSS)",
            },
            "prometheus": {
                "status": (
                    ("active" if self._prometheus is not None else "lazy_ready")
                    if self._cartridge_enabled.get("prometheus", True)
                    else "disabled"
                ),
                "endpoint": f"{anchor}/v1/prometheus/status",
                "oracle_endpoint": f"{anchor}/v1/prometheus/oracle/probe",
                "epoch_endpoint": f"{anchor}/v1/prometheus/epoch/status",
                "ghost_endpoint": f"{anchor}/v1/prometheus/ghost/status",
                "lazy_loaded": self._prometheus is None,
                "description": "CHIMERA-PROMETHEUS Empirical Axioms, Sovereign Epoch Arbiter, Galileo Science, PHANTOM-RPC Oracle, Ghost Pool & Native Micronucleus (0 B boot RSS)",
            },
            "ncm": {
                "status": (
                    ("active" if self._ncm is not None else "lazy_ready")
                    if self._cartridge_enabled.get("ncm", True)
                    else "disabled"
                ),
                "endpoint": f"{anchor}/v1/ncm/status",
                "abi_endpoint": f"{anchor}/v1/ncm/abi",
                "dispatch_endpoint": f"{anchor}/v1/ncm/dispatch",
                "pyramid_endpoint": f"{anchor}/v1/ncm/pyramid",
                "lazy_loaded": self._ncm is None,
                "subsystems_count": 7,
                "description": "CHIMERA-NCM (Waves 1-3): Pyramid-Context, Concept-Precog, 6B VSA-RVQ, PH-NCM Concept-Wire, Macro-NCM Swarm, Friston Adaptive-NCM & Out-of-Process Artillery (0 B boot RSS)",
            },
            "frontier": {
                "status": (
                    ("active" if self._frontier is not None else "lazy_ready")
                    if self._cartridge_enabled.get("frontier", True)
                    else "disabled"
                ),
                "endpoint": f"{anchor}/v1/frontier/status",
                "abi_endpoint": f"{anchor}/v1/frontier/abi",
                "activation_endpoint": f"{anchor}/v1/frontier/activation",
                "dispatch_endpoint": f"{anchor}/v1/frontier/dispatch",
                "evaluate_endpoint": f"{anchor}/v1/frontier/evaluate",
                "lazy_loaded": self._frontier is None,
                **(
                    {
                        "activation_mode": self._frontier.activation_status()["activation_mode"],
                        "all_tiers_open": self._frontier.activation_status()["all_tiers_open"],
                    }
                    if self._frontier is not None
                    else {}
                ),
                "subsystems_count": 42,
                "description": "CHIMERA-FRONTIER (Parts XXXII–XXXVII), with AXIOM-ZERO numerical, control, storage and protocol primitives, including the opt-in TRANSCENDENCE math engines and Functor-OS: Ozaki-II RNS, Blind RRNS, RNS-VSA, Combinatorial Wire, Coprime Cognition, KV-Compiler, E-Graph, Tropical Calculus, Pearl Do-Calculus, Koopman EDMD, 1-RTT IBLT, DDSketch, IVC Folding, CHIMERA-HIJACK (Dixon p-adic, GFNI/GF(2^64), Video Delta, RT-BVH, Prefill-Hijack, NTT/QMC) & CHIMERA-HYPERSTRUCTURES (Live GTX 1650 dp4a PTX, VCG Auction, Polar Codes, Wavelet Tree, Fugue CRDT, Fiedler Spectral Cut). Frontier loads on the first request.",
            },
        }
        for cname, cinfo in cartridges.items():
            en = True if cname == "connect" else bool(self._cartridge_enabled.get(cname, True))
            cinfo["enabled"] = en
            cinfo["evidence"] = self.evidence.evaluate(cname, enabled=en)
        ev_snap = self.evidence.snapshot({"connect": True, **self._cartridge_enabled}, include_extra=True)
        return {
            "ok": True,
            "schema": "chimera.capabilities.v1",
            "version": __version__,
            "package_version": __version__,
            "capability_version": "21.0.0",
            "genesis": {"protocol": 29, "status": "/v1/genesis/status",
                        "intent": "/v1/intent/submit", "loaded": self._genesis is not None},
            "cartridge_status_basis": "config_plus_live_evidence",
            "runtime_source_dir": str(Path(__file__).resolve().parents[2]).replace("\\", "/"),
            "node_name": self.daemon.config.node_name,
            "role": self.daemon.config.role,
            "os": platform.system().lower(),
            "pid": os.getpid(),
            "started_at": self.started_at,
            "anchor_url": anchor,
            "egress_proxy_url": self.egress.url,
            "egress_proxy_port": self.egress.addr[1],
            "peer_name": self.daemon.config.peer_name or "",
            "peer_ipv4": self.daemon.config.peer_ipv4 or "",
            "autoload": autoload_status(),
            "zero_weight": get_zero_weight_status(),
            "apps_summary": {
                "total": len(apps),
                "online": sum(1 for a in apps if a.get("online")),
                "linked": sum(1 for a in apps if a.get("linked")),
            },
            "evidence_summary": ev_snap["counts"],
            "cartridges": cartridges,
        }

    def write_beacons(self) -> list[str]:
        caps = self.capabilities()
        beacon = {
            **caps,
            "boot_token": self.boot_token,
            "written_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        raw = json.dumps(beacon, indent=2, ensure_ascii=False)
        written: list[str] = []
        self._beacon_paths = runtime_beacon_paths(Path(self.daemon.ops_dir), ephemeral=self.ephemeral)
        for p in self._beacon_paths:
            if _atomic_write_text(p, raw):
                written.append(str(p))
        if not self.ephemeral:
            write_agents_infra_doc(caps)
        return written

    def tray_summary(self) -> dict[str, Any]:
        """Read local app counts or a recent pulse without initiating remote probes."""
        with self._pulse_cache_lock:
            cached = self._pulse_cache_val
            if cached is not None and time.monotonic() - self._pulse_cache_ts < 15.0:
                return {
                    "apps_total": cached.get("apps_total", 0),
                    "apps_online": list(cached.get("apps_online") or []),
                    "host_cpu_pct": cached.get("host_cpu_pct"),
                    "gpu_temp_c": cached.get("gpu_temp_c"),
                }
        apps = self.registry.list_apps()
        return {
            "apps_total": len(apps),
            "apps_online": sum(1 for app in apps if app.get("online")),
        }

    def _invalidate_pulse(self) -> None:
        with self._pulse_cache_lock:
            self._pulse_cache_ts = self._mycelium_pulse_ts = 0.0
            self._pulse_cache_val = None
            if self._pulse_refresh is not None:
                self._pulse_refresh.set()
                self._pulse_refresh = None

    def pulse_summary(self) -> dict[str, Any]:
        """One collector per generation, with a distinct heartbeat per response."""
        while True:
            with self._pulse_cache_lock:
                now = time.monotonic()
                if self._pulse_cache_val is not None and now - self._pulse_cache_ts < 2.0:
                    self._pulse_beat += 1
                    return {**self._pulse_cache_val, "heartbeat": self._pulse_beat}
                pending = self._pulse_refresh
                if pending is None:
                    self._pulse_refresh = event = threading.Event()
            if pending is not None:
                pending.wait()
                continue
            try:
                metrics = self._collect_pulse(now)
                with self._pulse_cache_lock:
                    if self._pulse_refresh is event:
                        self._pulse_cache_val = metrics
                        self._pulse_cache_ts = time.monotonic()
                        self._pulse_beat += 1
                        return {**metrics, "heartbeat": self._pulse_beat}
            finally:
                with self._pulse_cache_lock:
                    if self._pulse_refresh is event:
                        self._pulse_refresh = None
                    event.set()

    def _collect_pulse(self, now_m: float) -> dict[str, Any]:
        apps = self.merged_apps()
        eg = self.egress.stats()
        vg = self.vgpu.routing_status()
        gpu = vg.get("gpu") or {}
        ccli = vg.get("colab_cli") or {}
        cauto = ccli.get("autonomous") or {}
        colab_cu = float(ccli.get("balance_cu") or 0.0)
        if colab_cu <= 0.0:
            try:
                cc = getattr(self.colab, "_status_cache", None)
                if cc and isinstance(cc, tuple) and len(cc) >= 2 and isinstance(cc[1], dict):
                    colab_cu = float((cc[1].get("usage") or {}).get("balance_cu") or 0.0)
            except Exception:
                pass
        hd = self.hyper_desk.status()
        vram_st = hd.get("vram_swap") or {}
        stasis_st = hd.get("stasis") or {}
        thermo_st = hd.get("thermostat") or {}
        gov = getattr(self.daemon, "host_governor", None)
        hm = gov.get_host_metrics() if gov else {}
        peer_online = bool(getattr(getattr(self.daemon, "config", None), "peer_ipv4", ""))
        # A passive heartbeat must not start an optional engine or open its databases.
        cosmos, omega = self._cosmos, self._omega
        th = cosmos.thermo.optimize_placement(
            host_metrics=hm, gpu=gpu, colab_cu=colab_cu, peer_online=peer_online
        ) if cosmos is not None else {}
        imm = cosmos.immune.stats() if cosmos is not None else {}
        zenv = cosmos.zero_env.stats() if cosmos is not None else {}
        om = omega.status() if omega is not None else {}
        gen = om.get("active_genome") or {}
        reclaimed_mb = (
            float(hd.get("cryo_est_ws_reclaimed_mb") or 0.0)
            + float(hd.get("orphans_commit_reclaimed_mb") or 0.0)
            + float(hd.get("hydra_trimmed_mb") or 0.0)
            + float(stasis_st.get("total_ws_reclaimed_mb") or 0.0)
        )
        if (now_m - self._unify_check_ts) >= 30.0:
            self._unify_check_ts = now_m
            self._unify_active_cache = (chimera_home_dir() / "unify.json").is_file()
        with self._openai_models_lock:
            oai_cnt = len(self._openai_models_cache) or 3
        host_cpu = hm.get("cpu_pct")
        real_cpu = round(float(host_cpu), 1) if host_cpu is not None else round(float(th.get("cpu_pct") or 0.0), 1)
        # Compact living-organism telemetry (never triggers lazy-load in ephemeral tests!)
        bus_live = getattr(self, "_agent_bus", None) or self.__dict__.get("agent_bus")
        noo_live = getattr(getattr(bus_live, "symbiont", None), "_noosphere", None) if bus_live is not None else None
        eid_live = getattr(getattr(bus_live, "symbiont", None), "_eidolon", None) if bus_live is not None else None
        org_data: dict[str, Any] = {"alive": False, "mcp_tools": 43}
        if noo_live is not None:
            try:
                ns = noo_live.status()
                ap = ns.get("autonomic_pulse") or {}
                bs = ns.get("bidirectional_sync") or {}
                im = ns.get("immune") or {}
                mc = ns.get("metacognition") or {}
                ws = ns.get("workspace") or {}
                sub = ns.get("subconscious") or {}
                dr = ns.get("dreamer") or {}
                pv = bs.get("peer_vitals") or {}
                eg_st = ns.get("source_echo_guard") or {}
                org_data = {
                    "alive": bool(ap.get("alive")),
                    "ticks": int(ap.get("ticks") or 0),
                    "tick_ms": round(float(ap.get("last_tick_ms") or 0.0), 1),
                    "pain": round(float(im.get("last_pain_score") or 0.0), 2),
                    "antibodies": int(im.get("antibodies_emitted") or 0),
                    "gc_trims": int(im.get("gc_trims_total") or 0),
                    "fatigue": round(float(mc.get("cognitive_fatigue") or 0.0), 2),
                    "ws_items": int(ws.get("total_items") or 0),
                    "ws_top": [
                        {"k": str(it.get("kind") or "")[:16], "s": str(it.get("summary") or "")[:96]}
                        for it in (ws.get("top_items") or [])[:3]
                    ],
                    "dreams": int(dr.get("dreams_completed") or 0),
                    "has_epiphany": bool(dr.get("has_epiphany")),
                    "sub_hits": int(sub.get("offloaded_locally_total") or sub.get("handled_total") or 0),
                    "sub_saved": int(sub.get("google_tokens_saved_total") or 0),
                    "sync_on": bool(bs.get("enabled")),
                    "sync_cnt": int(bs.get("sync_count") or 0),
                    "sync_err": int(bs.get("sync_errors") or 0),
                    "sync_rtt": round(float(bs.get("last_rtt_ms") or 0.0), 1),
                    "peer_node": str(pv.get("node") or ""),
                    "peer_rss": round(float(pv.get("rss_mb") or 0.0), 1),
                    "echo_hits": int(eg_st.get("echo_hits") or 0),
                    "mcp_tools": 43,
                }
            except Exception:
                pass
        if eid_live is not None:
            try:
                es = eid_live.status()
                org_data["eidolon"] = {
                    "scout": int((es.get("scout") or {}).get("scans") or 0),
                    "fuzz": int((es.get("silent_fuzzer") or {}).get("runs") or 0),
                    "precog": int((es.get("precog_twin") or {}).get("verifies") or 0),
                    "syn_proj": len((es.get("synesthesia") or {}).get("projects_indexed") or []),
                    "syn_mem": int((es.get("synesthesia") or {}).get("memories_indexed") or 0),
                    "bg_req": bool((es.get("maintenance_lock") or {}).get("blue_green_required")),
                }
            except Exception:
                pass

        # Fast cached Tquota PRISM/Cold-Bridge snapshot (non-ephemeral only, 4s TTL, 0.28s timeout)
        prism_data: dict[str, Any] = getattr(self, "_prism_pulse_cache", None) or {}
        if not self.ephemeral and (now_m - float(getattr(self, "_prism_pulse_ts", 0.0))) >= 4.0:
            self._prism_pulse_ts = now_m
            try:
                opener = direct_opener()
                with opener.open("http://127.0.0.1:12500/api/gemini/prism", timeout=0.28) as r:
                    pr = json.loads(r.read(65536).decode("utf-8", errors="replace"))
                if isinstance(pr, dict) and pr.get("ok"):
                    inv = pr.get("invariants") or {}
                    sqd = pr.get("sideQueryDedupe") or {}
                    wf = pr.get("singleAccountWavefront") or {}
                    prism_data = {
                        "ok": True,
                        "gate": bool(pr.get("gatePass")),
                        "hit_pct": pr.get("cacheHitPct"),
                        "turns": int(pr.get("turnsObserved") or 0),
                        "edits": int(pr.get("prefixEditsObserved") or 0),
                        "saved_tok": int(pr.get("totalSavedTokens") or 0),
                        "saved_wk": float(pr.get("savedWeeklyPct") or 0.0),
                        "sq_hits": int(sqd.get("exactHits") or 0) + int(sqd.get("semanticBurstHits") or 0),
                        "sub_hits": int(pr.get("subconsciousLocalHits") or 0),
                        "cb_hits": int(pr.get("coldBridgeHits") or 0),
                        "cb_on": bool(inv.get("coldBridgeToCodexEnabled")),
                        "sub_on": bool(inv.get("subconsciousLocalEnabled")),
                        "xhigh_ok": not bool(pr.get("effortMutationAllowed")),
                        "wf_sessions": int(wf.get("activeWarmSessions") or 0),
                        "wf_kv": int(wf.get("totalWarmKvTokens") or 0),
                    }
                    self._prism_pulse_cache = prism_data
            except Exception:
                pass

        # Lightweight lazy-safe Mycelium 3-Node sovereignty & hardware telemetry (0 B boot cost)
        myc_data: dict[str, Any] = getattr(self, "_mycelium_pulse_cache", None) or {}
        if self._mycelium is not None:
            try:
                ms = self._mycelium.status()
                lp_peers = {
                    str(p.get("name") or ""): p
                    for p in ((ms.get("last_probe") or {}).get("peers") or [])
                    if isinstance(p, dict)
                }
                myc_data = {
                    "mode": str(ms.get("mode") or "island"),
                    "role": str(ms.get("role") or "workstation"),
                    "node": str(ms.get("node_name") or ""),
                    "os": str(ms.get("os") or ""),
                    "lan": str(ms.get("lan_ip") or ""),
                    "ip": str(ms.get("tailscale_ip") or ""),
                    "cpu_t": int(ms.get("local_cpu_threads") or os.cpu_count() or 4),
                    "ram_gb": round(float(ms.get("local_ram_total_gb") or 0.0), 1),
                    "vault": str(ms.get("cold_vault_dir") or ""),
                    "peers": [
                        {
                            "n": str(p.get("name") or ""),
                            "r": str(p.get("role") or ""),
                            "up": bool((lp_peers.get(str(p.get("name") or "")) or {}).get("reachable", True)),
                            "ms": (lp_peers.get(str(p.get("name") or "")) or {}).get("rtt_ms"),
                            "via": str(
                                (lp_peers.get(str(p.get("name") or "")) or {}).get("route")
                                or (f"via:{p.get('relay_via')}" if p.get("relay_via") else "direct")
                            ),
                            "ip": str(p.get("tailscale_ip") or ""),
                            "lan": str(p.get("lan_ip") or ""),
                            "cpu_t": int(p.get("cpu_threads") or 0),
                            "ram_gb": round(float(p.get("ram_gb") or 0.0), 1),
                            "vault": bool(p.get("cold_vault_dir")),
                            "caps": list(p.get("capabilities") or [])[:4],
                        }
                        for p in (ms.get("peers") or [])[:6]
                    ],
                }
                if self._hyperion is not None:
                    try:
                        myc_data["imm"] = len(self._hyperion._load_immune_swarm())
                    except Exception:
                        pass
                self._mycelium_pulse_cache = myc_data
            except Exception:
                pass
        elif not self.ephemeral and (now_m - float(getattr(self, "_mycelium_pulse_ts", 0.0))) >= 3.0:
            self._mycelium_pulse_ts = now_m
            try:
                tpath = chimera_home_dir() / "topology.json"
                if tpath.is_file():
                    tc = json.loads(tpath.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(tc, dict):
                        peers_d = tc.get("peers") if isinstance(tc.get("peers"), dict) else {}
                        imm_cnt = 0
                        imp = chimera_home_dir() / "immune_swarm.json"
                        if imp.is_file():
                            try:
                                imm_cnt = len((json.loads(imp.read_text(encoding="utf-8", errors="replace")).get("antibodies") or []))
                            except Exception:
                                pass
                        myc_data = {
                            "mode": str(tc.get("mode") or "island"),
                            "role": str(tc.get("role") or "workstation"),
                            "node": str(tc.get("node_name") or ""),
                            "os": platform.system().lower(),
                            "lan": str(tc.get("lan_ip") or ""),
                            "ip": str(tc.get("tailscale_ip") or ""),
                            "cpu_t": int(os.cpu_count() or 4),
                            "ram_gb": round(float(hm.get("total_ram_gb") or 0.0), 1),
                            "vault": str(tc.get("cold_vault_dir") or ""),
                            "imm": imm_cnt,
                            "peers": [
                                {
                                    "n": str(p.get("name") or k),
                                    "r": str(p.get("role") or ""),
                                    "up": True,
                                    "ms": None,
                                    "via": f"via:{p.get('relay_via')}" if p.get("relay_via") else "direct",
                                    "ip": str(p.get("tailscale_ip") or ""),
                                    "lan": str(p.get("lan_ip") or ""),
                                    "cpu_t": int(p.get("cpu_threads") or 0),
                                    "ram_gb": round(float(p.get("ram_gb") or 0.0), 1),
                                    "vault": bool(p.get("cold_vault_dir")),
                                    "caps": list(p.get("capabilities") or [])[:4],
                                }
                                for k, p in list(peers_d.items())[:6]
                                if isinstance(p, dict)
                            ],
                        }
                        self._mycelium_pulse_cache = myc_data
            except Exception:
                pass

        return {
            "version": "27.0.0",
            "organism": org_data,
            "prism": prism_data,
            "mycelium": myc_data,
            "anchor_url": self.anchor_url,
            "egress_proxy_url": self.egress.url,
            "apps_online": [a["app"] for a in apps if a.get("online")],
            "apps_linked": [a["app"] for a in apps if a.get("linked")],
            "apps_total": len(apps),
            "egress_requests": eg.get("requests_total", 0),
            "egress_hit_pct": eg.get("hit_rate_pct", 0.0),
            "egress_dlp_blocked": eg.get("dlp_blocked", 0),
            "egress_bytes_saved": eg.get("bytes_saved", 0),
            "pulse_seq": self.pulse.stats().get("latest_seq", 0),
            "search_docs": self.search.stats().get("docs", 0),
            "blackbox_frames": self.blackbox.stats().get("buffered_frames", 0),
            "vgpu_ready": vg.get("gpu_ready", False),
            "colab_online": vg.get("colab_online", 0),
            "colab_cu": round(colab_cu, 1),
            "colab_mode": str(cauto.get("mode_label") or "AUTO:SLEEP"),
            "colab_warm_reuses": int(cauto.get("warm_reuses") or 0),
            "colab_auto_reaped": int(cauto.get("auto_reaped") or 0),
            "colab_execs": int(cauto.get("executions") or 0),
            "openai_models_count": oai_cnt,
            "unify_active": self._unify_active_cache,
            "gpu_name": str(gpu.get("name") or "CPU/Peer"),
            "gpu_temp_c": gpu.get("temp_c"),
            "gpu_util_pct": gpu.get("util_pct"),
            "vram_total_mb": gpu.get("vram_total_mb") or 0,
            "vram_used_mb": gpu.get("vram_used_mb") or 0,
            "vram_free_mb": gpu.get("vram_free_mb") or 0,
            "host_cpu_pct": real_cpu,
            "host_free_ram_gb": round(float(hm.get("free_ram_gb") or 0.0), 2),
            "immortal_jobs": self.jobs.stats().get("total_jobs", 0),
            "browser_sessions": self.browser.status().get("active_sessions", 0),
            "zygote_execs": self.zygote.status().get("executions", 0),
            "ghost_runs": self.ghost.status().get("runs", 0),
            "vault_sql_dbs": int(self.vault_sql.status().get("db_count") or 0),
            "hyper_desk": {
                "reclaimed_mb": round(reclaimed_mb, 1),
                "cryo_procs": int(hd.get("cryo_trimmed_procs") or 0) + int(stasis_st.get("active_stasis_pids") or 0),
                "wall_pinned": int(hd.get("silicon_wall_pinned_procs") or 0),
                "orphans": int(hd.get("orphans_reaped") or 0),
                "hydra_mb": round(float(hd.get("hydra_trimmed_mb") or 0.0), 1),
                "vram_yield_ms": round(float(vram_st.get("last_yield_ms") or 0.0), 1),
                "sync_dam": bool(hd.get("sync_dam_active")),
                "autonomic_on": bool((hd.get("autonomic") or {}).get("running")),
                "thermostat_state": str(thermo_st.get("state") or "CRYO_ECO_99"),
                "cpu_cap_pct": int(thermo_st.get("cpu_max_pct") or 100),
            },
            "thermo": {
                "engine_loaded": cosmos is not None,
                "regime": str(thermo_st.get("state") or th.get("regime") or "COOL_LOCAL_HYBRID"),
                "watts": round(float(th.get("est_host_watts") or 0.0), 1),
                "cpu_pct": real_cpu,
                "ssd_save_pct": round(float((th.get("ssd_barrier") or {}).get("write_reduction_pct") or 0.0), 1),
                "zero_env_pct": round(float(zenv.get("dedup_saved_pct") or 0.0), 1),
                "quarantined": len(imm.get("quarantined_actors") or []),
                "ransomware_trips": int(imm.get("ransomware_trips") or 0),
            },
            "omega": {
                "engine_loaded": omega is not None,
                "genome": str(gen.get("codec") or "lz4_simd"),
                "gen": int(gen.get("generation") or 1),
                "score": round(float(gen.get("score") or 0.0), 1),
                "akashic_hits": int(om.get("akashic_hits") or 0),
                "precog_hits": int(om.get("precog_hits") or 0),
                "ctrl_z_depth": int(om.get("ctrl_z_depth") or 0),
            },
            "cartridges": dict(self._cartridge_enabled),
        }

    def handle_get(
        self,
        parsed: urllib.parse.ParseResult,
        headers: Any,
        *,
        client_ip: str | None = None,
    ) -> tuple[int, dict[str, Any]] | None:
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path.startswith("/v1/genesis/"):
            return self._genesis_request("GET", path, {})

        if path in ("/.well-known/chimera.json", "/v1/discover", "/v1/capabilities"):
            return 200, self.capabilities()

        if path == "/v1/smi":
            caps = self.capabilities()
            apps = self.merged_apps()
            known_ports = {int(self.daemon.http_addr[1]), int(self.egress.addr[1])}
            known_ports |= {int(a.get("port") or 0) for a in apps if int(a.get("port") or 0) > 0}
            unlinked = self.port_scanner.scan(exclude_ports=known_ports)[:12]
            return 200, {
                "ok": True,
                "capabilities": caps,
                "apps": apps,
                "unlinked_ports": unlinked,
                "egress": self.egress.stats(),
                "egress_domains": self.egress.domain_bandit_stats()[:10],
                "pulse": self.pulse.stats(),
                "search": self.search.stats(),
                "blackbox": self.blackbox.stats(),
                "secrets": self.secrets.stats(),
                "cassettes": self.egress.list_cassettes(limit=10),
                "vgpu": self.vgpu.status(),
                "jobs": self.jobs.stats(),
                "browser": self.browser.status(),
                "zygote": self.zygote.status(),
                "canary": self.canary.stats(),
                "vault_sql": self.vault_sql.status(),
                "ghost": self.ghost.status(),
                "hyper_desk": self.hyper_desk.status(),
                "cosmos": self.cosmos.status(),
                "omega": self.omega.status(),
                "cartridge_toggles": dict(self._cartridge_enabled),
            }

        if path == "/v1/apps/list":
            apps = self.registry.list_apps()
            if qs.get("view") == ["registry"]:
                return 200, {"ok": True, "apps": apps}
            known_ports = {int(self.daemon.http_addr[1]), int(self.egress.addr[1])}
            known_ports |= {int(a.get("port") or 0) for a in apps if int(a.get("port") or 0) > 0}
            return 200, {
                "ok": True,
                "apps": apps,
                "unlinked_ports": self.port_scanner.scan(exclude_ports=known_ports)[:16],
            }

        if path == "/v1/egress/stats":
            return 200, {"ok": True, "egress": self.egress.stats()}

        if path == "/v1/egress/domains":
            return 200, {"ok": True, "domains": self.egress.domain_bandit_stats()}

        if path == "/v1/egress/pops":
            return 200, {
                "ok": True,
                "pops": self.egress.pop_bandit_stats(),
                "sticky_pins": self.egress.sticky_pin_stats(),
            }

        if path in ("/v1/evolution/audit", "/v1/egress/cooldowns"):
            denied = self._admit_operator_route(headers, client_ip)
            if denied is not None:
                return denied
            if path == "/v1/egress/cooldowns":
                return 200, {"ok": True, "cooldowns": self.egress.export_cooldowns()}

            from ..omega_spine.akashic_cortex import _default_db_path
            from .rem_dreamer import run_rem_cycle

            db_path = (Path(self.daemon.ops_dir) / "omega_akashic.sqlite"
                       if self.ephemeral and not os.environ.get("CHIMERA_AKASHIC_DB") else _default_db_path())
            traj_paths = () if self.ephemeral else (
                chimera_home_dir() / "cerebellum" / "verified_trajectories.jsonl",
            )
            return 200, run_rem_cycle(beacon=self.capabilities(), egress_stats=self.egress.stats(),
                                      trajectory_paths=traj_paths,
                                      akashic_db_path=db_path if db_path.is_file() else None)

        if path == "/v1/openai/conduit/stats":
            return 200, {"ok": True, "conduit": self.openai_conduit_stats()}

        if path == "/v1/openai/forensics":
            lim = max(1, min(64, int((qs.get("limit") or ["32"])[0] or 32)))
            return 200, {
                "ok": True,
                "conduit": self.openai_conduit_stats(),
                "forensics": self.blackbox.query_forensics(kind="kv_prefix_break", limit=lim),
                "sticky_pins": self.egress.sticky_pin_stats(),
            }

        if path == "/v1/openai/precog/stats":
            return 200, {"ok": True, "precog": self._precog_pool.stats()}

        if path == "/v1/openai/turns":
            lim = max(1, min(64, int((qs.get("limit") or ["20"])[0] or 20)))
            with self._openai_conduit_lock:
                turns = list(reversed(list(self._turn_ledger.values())[-lim:]))
            return 200, {
                "ok": True,
                "turns": turns,
                "checkpoints": self._turn_tm.list_checkpoints(limit=lim),
            }

        if path == "/v1/spore/status":
            st_sp = self._spore.status()
            st_sp["watch"] = self._spore_watcher.status()
            return 200, st_sp

        if path == "/v1/spore/watch":
            return 200, self._spore_watcher.status()

        if path == "/v1/dna/list":
            return 200, {"ok": True, "models": self._dna.list_all()}

        if path == "/v1/dna/rank":
            tc = str((qs.get("task_class") or ["general"])[0] or "general")
            return 200, {"ok": True, "task_class": tc, "ranked": self._dna.rank_models(task_class=tc)}

        if path == "/v1/vgpu/workers/list":
            return 200, {"ok": True, "workers": self.vgpu.list_remote_workers()}

        if path == "/v1/vgpu/colab/status":
            refresh = (qs.get("refresh") or ["0"])[0].lower() in ("1", "true", "yes")
            return 200, self.colab.status(refresh=refresh)

        if path == "/v1/vgpu/colab/policy":
            return 200, {"ok": True, "policy": self.colab.get_policy(), "autonomous": self.colab.autonomous_state()}

        if path == "/v1/unify/status":
            from .unify import unify_status

            return 200, unify_status()

        if path == "/v1/openai/v1/models":
            now_m = time.monotonic()
            with self._openai_models_lock:
                age_m = now_m - self._openai_models_ts
                cached_copy = list(self._openai_models_cache) if self._openai_models_cache else []
                already_refreshing = self._openai_models_refreshing
            # Fast RAM SWR hit: serve immediately < 2ms when fresh (<60s) or stale (<300s, refresh in background)
            if cached_copy and age_m < 60.0:
                return 200, {"object": "list", "data": cached_copy, "chimera_cache": "fresh"}

            def _refresh_models_from_gateways(hdr_snap: dict[str, Any]) -> list[dict[str, Any]]:
                t_now = time.monotonic()
                models_out: list[dict[str, Any]] = [
                    {"id": "chimera-vsa-embed-256", "object": "model", "owned_by": "chimera-vgpu-avx2"},
                    {"id": "chimera-cuda-embed", "object": "model", "owned_by": "chimera-colab-elastic"},
                    {"id": "chimera-colab-elastic", "object": "model", "owned_by": "chimera-colab-elastic"},
                ]
                gateways = self._discover_openai_gateways(hdr_snap)
                import urllib.request as _ur

                opener = direct_opener()
                seen = {m["id"] for m in models_out}
                for base_url, extra_hdrs in gateways:
                    murl = f"{base_url}/v1/models" if not base_url.endswith("/v1") else f"{base_url}/models"
                    # Allow up to 2.5s for slow local relays (e.g., Tquota cold spikes) so models are never dropped
                    tout = 2.5
                    try:
                        req_hdrs = dict(extra_hdrs)
                        if hdr_snap.get("Authorization"):
                            req_hdrs["Authorization"] = str(hdr_snap.get("Authorization"))
                        req = _ur.Request(murl, headers=req_hdrs, method="GET")
                        with opener.open(req, timeout=tout) as r:
                            rem = json.loads(r.read().decode("utf-8"))
                        for item in (rem.get("data") or []):
                            mid = item.get("id")
                            if mid:
                                with self._openai_models_lock:
                                    self._openai_model_routes[str(mid)] = (base_url, t_now + 180.0)
                                if mid not in seen:
                                    models_out.append(item)
                                    seen.add(mid)
                    except Exception:
                        continue
                with self._openai_models_lock:
                    if len(models_out) > 3 or not self._openai_models_cache:
                        self._openai_models_cache = list(models_out)
                        self._openai_models_ts = time.monotonic()
                    self._openai_models_refreshing = False
                return models_out

            hdr_snap = dict(headers.items()) if hasattr(headers, "items") else {}
            if cached_copy and age_m < 300.0:
                if not already_refreshing:
                    with self._openai_models_lock:
                        self._openai_models_refreshing = True
                    threading.Thread(
                        target=_refresh_models_from_gateways,
                        args=(hdr_snap,),
                        daemon=True,
                        name="chimera-models-swr",
                    ).start()
                return 200, {"object": "list", "data": cached_copy, "chimera_cache": "stale_revalidating"}

            models = _refresh_models_from_gateways(hdr_snap)
            return 200, {"object": "list", "data": models, "chimera_cache": "refreshed"}

        if path == "/v1/ghost/status":
            return 200, self.ghost.status()

        if path == "/v1/cassettes":
            cid = (qs.get("id") or [""])[0]
            if cid:
                item = self.egress.get_cassette(cid)
                if item is None:
                    return 404, {"error": "cassette_not_found"}
                return 200, {"ok": True, "cassette": item}
            return 200, {"ok": True, "cassettes": self.egress.list_cassettes(limit=25)}

        if path == "/v1/pulse/events":
            topic = (qs.get("topic") or ["*"])[0]
            since = int((qs.get("since") or ["0"])[0] or 0)
            limit = int((qs.get("limit") or ["50"])[0] or 50)
            wait_ms = int((qs.get("wait_ms") or ["0"])[0] or 0)
            return 200, self.pulse.poll(topic=topic, since=since, limit=limit, wait_ms=wait_ms)

        if path == "/v1/pulse/kv":
            key = (qs.get("key") or [""])[0]
            if not key:
                return 400, {"error": "missing_key"}
            return 200, self.pulse.kv_get(key)

        if path in ("/v1/pulse", "/v1/pulse/stats"):
            return 200, {"ok": True, "pulse": self.pulse.stats()}

        if path == "/v1/search":
            q = (qs.get("q") or [""])[0]
            ns = (qs.get("namespace") or ["global"])[0]
            top_k = int((qs.get("top_k") or ["10"])[0] or 10)
            return 200, self.search.search(query=q, namespace=ns, top_k=top_k)

        if path == "/v1/search/stats":
            return 200, {"ok": True, "search": self.search.stats()}

        if path == "/v1/blackbox/status":
            return 200, {
                "ok": True,
                "blackbox": self.blackbox.stats(),
                "freezes": self.blackbox.list_freezes(limit=10),
            }

        if path == "/v1/infra/pain-truth":
            from .infra_shield import evaluate_pain_truth

            return 200, evaluate_pain_truth(daemon=self.daemon, ops_dir=Path(self.daemon.ops_dir))

        if path == "/v1/infra/wal":
            from .infra_shield import scan_sqlite_wal_bloat

            return 200, scan_sqlite_wal_bloat()

        if path == "/v1/infra/ring":
            from .infra_shield import TelemetryRing

            lim = max(1, min(128, int((qs.get("limit") or ["32"])[0] or 32)))
            with self._engine_lock:
                if self._engines_closed:
                    raise RuntimeError("substrate_closed")
                if self._telemetry_ring is None:
                    ring_dir = Path(self.daemon.ops_dir) if self.ephemeral else (Path.home() / ".chimera")
                    self._telemetry_ring = TelemetryRing(ring_dir / "telemetry.ring")
                return 200, self._telemetry_ring.read_recent(limit=lim)

        if path in ("/v1/evolution/scientist/status", "/v1/evolution/scientist/receipts"):
            denied = self._admit_operator_route(headers, client_ip)
            if denied is not None:
                return denied
            from .scientist_engine import ChimeraScientistEngine

            ops_p = Path(self.daemon.ops_dir)
            ch_dir = ops_p if self.ephemeral else None
            repo_root = Path(__file__).resolve().parents[2]
            eng = ChimeraScientistEngine(repo_root=repo_root, chimera_home=ch_dir, ops_dir=ops_p)
            if path == "/v1/evolution/scientist/status":
                return 200, eng.status()
            lim = max(1, min(100, int((qs.get("limit") or ["20"])[0] or 20)))
            return 200, eng.dispatch("list_receipts", limit=lim)

        if path == "/v1/evolution/stability/status":
            denied = self._admit_operator_route(headers, client_ip)
            if denied is not None:
                return denied
            from .stability_core import ChimeraStabilityCore

            ops_p = Path(self.daemon.ops_dir)
            ch_dir = ops_p if self.ephemeral else None
            repo_root = Path(__file__).resolve().parents[2]
            return 200, ChimeraStabilityCore(repo_root=repo_root, chimera_home=ch_dir).status()

        if path.startswith("/v1/evolution/"):
            from . import organism_evolution as _evo

            ops_p = Path(self.daemon.ops_dir)
            if path == "/v1/evolution/status":
                return 200, _evo.organism_evolution_status(daemon=self.daemon, ops_dir=ops_p)
            if path == "/v1/evolution/metabolic":
                return 200, _evo.compute_metabolic_report(ops_dir=ops_p)
            if path == "/v1/evolution/epigenetics":
                return 200, _evo.express_epigenetic_phenotype()
            if path == "/v1/evolution/reflexes":
                return 200, _evo.SpinalReflexCompiler().list_reflexes()
            if path == "/v1/evolution/immunity/export":
                return 200, _evo.export_signed_immune_packet(daemon=self.daemon, ops_dir=ops_p)
            return 404, {"ok": False, "error": f"unknown_evolution_route:{path}"}

        if path.startswith("/v1/breakthrough/"):
            from . import breakthrough_core as _bt
            from .infra_shield import find_chimera_shim_binary

            env_ch = os.environ.get("CHIMERA_HOME", "").strip()
            ch_arg = Path(env_ch).expanduser() if env_ch else None
            ch = _bt._chimera_home(ch_arg)

            if path == "/v1/breakthrough/corpses":
                return 200, _bt.scan_living_corpses(chimera_home=ch_arg)

            if path == "/v1/breakthrough/swallows":
                thr = max(1, int((qs.get("threshold") or ["3"])[0] or 3))
                return 200, _bt.get_silent_swallows(threshold=thr)

            if path == "/v1/breakthrough/scars":
                lim = max(1, min(200, int((qs.get("limit") or ["50"])[0] or 50)))
                scars = _bt.load_auto_scars(chimera_home=ch, max_scars=lim)
                return 200, {
                    "ok": True,
                    "count": len(scars),
                    "scar_dir": str(ch / "auto_scars"),
                    "scars": scars,
                }

            if path in ("/v1/breakthrough/drift", "/v1/breakthrough/status"):
                refresh = str((qs.get("refresh") or ["0"])[0] or "0").lower() in ("1", "true", "yes")
                local_genome = _bt.collect_software_genome(chimera_home=ch, force_refresh=refresh)
                gossip_p = ch / "gossip_immunity.json"
                gdata: dict[str, Any] = {}
                if gossip_p.is_file():
                    try:
                        parsed_g = json.loads(gossip_p.read_text(encoding="utf-8", errors="replace"))
                        if isinstance(parsed_g, dict):
                            gdata = parsed_g
                    except Exception as exc:
                        _bt.record_swallow(exc, context="substrate.breakthrough.read_gossip")
                peers_map = gdata.get("peers") if isinstance(gdata.get("peers"), dict) else {}
                peer_genomes = {
                    pname: pval["software_genome"]
                    for pname, pval in peers_map.items()
                    if isinstance(pval, dict)
                    and isinstance(pval.get("software_genome"), dict)
                    and pval["software_genome"]
                }
                drift = _bt.detect_cluster_drift(local_genome, peer_genomes)
                if path == "/v1/breakthrough/drift":
                    return 200, {
                        "ok": True,
                        "local_genome": local_genome,
                        "peer_genomes": peer_genomes,
                        **drift,
                    }
                corpses = _bt.scan_living_corpses(chimera_home=ch_arg)
                swallows = _bt.get_silent_swallows()
                scars = _bt.load_auto_scars(chimera_home=ch, max_scars=50)
                shim_bin = find_chimera_shim_binary()
                return 200, {
                    "ok": True,
                    "schema": "chimera.breakthrough.v1",
                    "chimera_home": str(ch),
                    "shim_binary": str(shim_bin) if shim_bin else None,
                    "software_genome": local_genome,
                    "living_corpses": corpses,
                    "silent_swallows": swallows,
                    "auto_scars": {
                        "count": len(scars),
                        "scar_dir": str(ch / "auto_scars"),
                        "scars": scars[:20],
                    },
                    "cluster_drift": drift,
                }

            if path == "/v1/breakthrough/spore/export":
                from .. import __version__ as _chimera_ver

                sp = ch / "peer.secret"
                secret = sp.read_bytes().strip() if sp.is_file() else b""
                if not secret:
                    return 403, {"ok": False, "error": "missing_peer_secret"}
                include_bundle = str((qs.get("include_bundle") or ["0"])[0] or "0").lower() in (
                    "1",
                    "true",
                    "yes",
                )
                epoch = str((qs.get("epoch") or [""])[0] or "").strip()
                if not epoch:
                    rel_root = _bt._default_releases_root(ch_arg)
                    desired_p = rel_root / "DESIRED_RELEASE.json"
                    if desired_p.is_file():
                        try:
                            desired = json.loads(desired_p.read_text(encoding="utf-8", errors="replace"))
                            if isinstance(desired, dict):
                                epoch = str(desired.get("epoch") or "").strip()
                        except Exception as exc:
                            _bt.record_swallow(exc, context="substrate.breakthrough.read_desired_release")
                if not epoch:
                    epoch = f"v{_chimera_ver}"
                release_dir = Path(__file__).resolve().parents[2]
                try:
                    spore = _bt.build_signed_release_spore(release_dir, epoch, secret)
                except (ValueError, FileNotFoundError) as exc:
                    return 400, {"ok": False, "error": str(exc)}
                tar_bytes = spore.pop("tar_bytes", b"")
                spore["bundle_included"] = include_bundle
                if include_bundle:
                    spore["tar_gz_b64"] = base64.b64encode(tar_bytes).decode("ascii")
                return 200, spore

            return 404, {"ok": False, "error": f"unknown_breakthrough_route:{path}"}

        if path == "/v1/blackbox/forensics":
            kind = str((qs.get("kind") or [""])[0] or "")
            lim = max(1, min(64, int((qs.get("limit") or ["32"])[0] or 32)))
            return 200, {
                "ok": True,
                "forensics": self.blackbox.query_forensics(kind=kind, limit=lim),
                "stats": self.blackbox.stats(),
            }

        if path == "/v1/cartridges":
            return 200, {"ok": True, "cartridges": dict(self._cartridge_enabled)}

        if path == "/v1/vgpu/status":
            return 200, self.vgpu.status()

        if path == "/v1/jobs/list":
            app = (qs.get("app") or [""])[0] or None
            lim = int((qs.get("limit") or ["30"])[0] or 30)
            return 200, {"ok": True, "jobs": self.jobs.list_jobs(app=app, limit=lim), "stats": self.jobs.stats()}

        if path == "/v1/jobs/resume":
            jid = (qs.get("job_id") or [""])[0]
            if not jid:
                return 400, {"error": "missing_job_id"}
            res = self.jobs.resume_job(jid)
            if res is None:
                return 404, {"error": "job_not_found"}
            return 200, res

        if path == "/v1/browser/status":
            return 200, self.browser.status()

        if path == "/v1/zygote/status":
            return 200, self.zygote.status()

        if path == "/v1/vault-sql/status":
            return 200, self.vault_sql.status()

        if path == "/v1/vault-sql/snapshot":
            name = (qs.get("name") or [""])[0]
            since_sha = (qs.get("since_sha256") or [""])[0]
            try:
                return 200, self.vault_sql.export_snapshot(
                    name=name, since_sha256=since_sha, protocol=(qs.get("protocol") or ["1"])[0],
                    target_sha256=(qs.get("target_sha256") or [""])[0],
                    start_page=int((qs.get("start_page") or ["0"])[0]))
            except Exception as exc:
                return 404, {"error": str(exc)}

        if path == "/v1/dns/hosts-hint":
            apps = self.registry.list_apps()
            domains = sorted({a["domain"] for a in apps if a.get("domain")})
            hosts_line = ("127.0.0.1 " + " ".join(domains)) if domains else ""
            return 200, {
                "ok": True,
                "anchor_port": int(self.daemon.http_addr[1]),
                "domains": domains,
                "hosts_line": hosts_line,
                "usage_hint": "curl -H 'Host: radar.chimera.local' http://127.0.0.1:9780/api/health",
            }

        # --- v19-v23 CHIMERA-HYPERDESK & PHANTOM-SILICON GET routes ---
        if path == "/v1/hyperdesk/status":
            return 200, self.hyper_desk.status()
        if path == "/v1/hyperdesk/diagnose":
            return 200, self.hyper_desk.diagnose()
        if path == "/v1/hyperdesk/vram/status":
            return 200, {"ok": True, "vram_swap": self.hyper_desk.vram_swap.status()}
        if path == "/v1/hyperdesk/autonomic":
            return 200, self.hyper_desk.get_autonomic_status()
        if path == "/v1/hyperdesk/mirage/status":
            return 200, self.hyper_desk.mirage.status()
        if path == "/v1/hyperdesk/stasis/status":
            return 200, self.hyper_desk.stasis.status()
        if path == "/v1/hyperdesk/gpu-fence":
            return 200, self.hyper_desk.gpu_fence.status()
        if path == "/v1/hyperdesk/pwm/status":
            from ..native import native_focus_state, native_pwm_stats
            return 200, {"ok": True, "pwm": native_pwm_stats(), "focus": native_focus_state()}
        if path == "/v1/hyperdesk/thermostat":
            return 200, self.hyper_desk.thermostat.status()
        if path == "/v1/hyperdesk/soft-shield":
            return 200, self.hyper_desk.apply_soft_batch_shield(dry_run=True)
        if path == "/v1/exile/status":
            probe = (qs.get("probe") or ["0"])[0].lower() in ("1", "true", "yes")
            out = self.hyper_desk.exile.status(probe=probe)
            out["coordinator"] = self.exile_handoff.status()
            return 200, out
        if path == "/v1/exile/receipts":
            jid = (qs.get("job_id") or [""])[0].strip() or None
            lim = max(1, min(500, int((qs.get("limit") or ["50"])[0] or 50)))
            return 200, {
                "ok": True,
                "receipts": self.exile_handoff.receipts(job_id=jid, limit=lim),
                "coordinator": self.exile_handoff.status(),
                "jobs_stats": self.jobs.stats(),
            }
        if path == "/v1/truth-matrix":
            return 200, self.evidence.truth_matrix({"connect": True, **self._cartridge_enabled})
        if path == "/v1/evidence":
            cap = (qs.get("capability") or qs.get("cap") or [""])[0].strip()
            if cap:
                en = True if cap == "connect" else bool(self._cartridge_enabled.get(cap, True))
                return 200, {
                    "ok": True,
                    "capability": cap,
                    "evidence": self.evidence.evaluate(cap, enabled=en),
                }
            return 200, self.evidence.snapshot({"connect": True, **self._cartridge_enabled}, include_extra=True)

        # --- CHIMERA-ONE Organ 3: Zero-Spawn Agent Hyper-Bus & Symbiont GET routes ---
        if path == "/v1/agent/probe-stats":
            return 200, self.agent_bus.stats()
        if path == "/v1/agent/hive":
            repo_q = (qs.get("repo") or [""])[0] or None
            return 200, self.agent_bus.symbiont.hive.status(repo=repo_q)
        if path == "/v1/agent/precog":
            return 200, self.agent_bus.symbiont.precog.status()
        if path == "/v1/agent/capsule":
            cid = (qs.get("id") or ["latest"])[0]
            repo_q = (qs.get("repo") or [""])[0] or None
            if cid == "list":
                return 200, self.agent_bus.symbiont.capsules.list_capsules(repo=repo_q)
            res_c = self.agent_bus.symbiont.capsules.load(cid, repo=repo_q)
            return (200 if res_c.get("ok") else 404), res_c
        if path == "/v1/agent/bootstrap":
            repo_q = (qs.get("repo") or ["."])[0]
            aid = (qs.get("agent_id") or ["agent"])[0]
            return 200, self.agent_bus.symbiont.bootstrap_snapshot(repo_q, agent_id=aid)
        if path == "/v1/agent/coroner":
            return 200, self.agent_bus.symbiont.coroner.scan(auto_seed_immune=False)
        if path == "/v1/agent/worktree-epoch":
            rel_q = (qs.get("release_dir") or [""])[0] or None
            return 200, self.agent_bus.symbiont.worktree_epoch.epoch_status(rel_q)
        if path == "/v1/agent/release-promote":
            return 200, self.agent_bus.symbiont.release_promote.status()
        if path == "/v1/darwin/status":
            return 200, self.agent_bus.symbiont.darwin.status()
        if path == "/v1/darwin/genome":
            gid = (qs.get("genome_id") or [""])[0].strip()
            if gid:
                res_g = self.agent_bus.symbiont.darwin.dispatch("genome_export", genome_id=gid)
                return (200 if res_g.get("ok") else 404), res_g
            return 200, self.agent_bus.symbiont.darwin.dispatch("genome_list")
        if path == "/v1/aeon/status":
            return 200, self.agent_bus.symbiont.aeon.status()
        if path == "/v1/noosphere/status":
            return 200, self.agent_bus.symbiont.noosphere.status()
        if path == "/v1/noosphere/workspace":
            lim_raw = (qs.get("limit") or ["16"])[0]
            lim = int(lim_raw) if lim_raw.isdigit() else 16
            kind = (qs.get("kind") or [""])[0].strip() or None
            return 200, self.agent_bus.symbiont.noosphere.dispatch("workspace", limit=lim, kind=kind)
        if path == "/v1/noosphere/epiphany":
            return 200, self.agent_bus.symbiont.noosphere.dispatch("epiphany")
        if path == "/v1/noosphere/deploy-gate":
            svc = (qs.get("service") or ["tquota"])[0]
            return 200, self.agent_bus.symbiont.eidolon.dispatch("deploy_gate", service=svc)
        if path == "/v1/noosphere/panopticon":
            return 200, self.agent_bus.symbiont.eidolon.dispatch("panopticon")
        if path == "/v1/eidolon/status":
            return 200, self.agent_bus.symbiont.eidolon.status()

        # --- CHIMERA-MNEMOSYNE (Unified Zero-Loss Raw-Memory & Zero-Shell Execution) GET routes ---
        if path == "/v1/mnemosyne/status":
            return 200, self.agent_bus.symbiont.mnemosyne.status()
        if path == "/v1/mnemosyne/entropy-audit":
            return 200, self.agent_bus.symbiont.mnemosyne.dispatch("entropy_audit")
        if path == "/v1/mnemosyne/watchdog":
            return 200, self.agent_bus.symbiont.mnemosyne.dispatch("swarm_watchdog")
        if path == "/v1/agent/prime":
            repo_q = (qs.get("repo") or [""])[0]
            cid_q = (qs.get("cid") or qs.get("conversation_id") or ["agent"])[0]
            inc_raw = (qs.get("include_raw_recall") or ["1"])[0].lower() not in ("0", "false", "no")
            return 200, self.agent_bus.symbiont.mnemosyne.dispatch(
                "prime", repo=repo_q, cid=cid_q, include_raw_recall=inc_raw
            )

        # --- CHIMERA-PROMETHEUS (Waves 1-3 Empirical Evolution) GET routes ---
        if path == "/v1/prometheus" or path.startswith("/v1/prometheus/"):
            pr = self.prometheus
            if path in ("/v1/prometheus", "/v1/prometheus/status"):
                return 200, pr.status()
            if path == "/v1/prometheus/axioms":
                st_f = (qs.get("status") or [None])[0]
                return 200, pr.dispatch("axioms", filter_status=st_f)
            if path == "/v1/prometheus/epoch/status":
                return 200, pr.dispatch("epoch_status")
            if path == "/v1/prometheus/epoch/worktrees":
                repo_q = (qs.get("repo") or ["."])[0]
                return 200, pr.dispatch("worktrees", repo=repo_q, execute_prune=False)
            if path == "/v1/prometheus/galileo/status":
                return 200, pr.dispatch("galileo_status")
            if path == "/v1/prometheus/oracle/probe":
                repo_q = (qs.get("repo_dir") or [None])[0]
                rel_q = (qs.get("release_dir") or [None])[0]
                return 200, pr.dispatch("oracle_probe", repo_dir=repo_q, release_dir=rel_q)
            if path == "/v1/prometheus/oracle/brief":
                repo_q = (qs.get("repo_dir") or [None])[0]
                return 200, pr.dispatch("morning_brief", repo_dir=repo_q)
            if path == "/v1/prometheus/ghost/status":
                return 200, pr.dispatch("ghost_status")
            if path == "/v1/prometheus/spine/status":
                return 200, pr.dispatch("spine_status")
            return 404, {"ok": False, "error": f"unknown_prometheus_route:{path}"}

        # --- CHIMERA KIOXIA-64G PHYSICAL ORGAN GET routes (Protected by dashboard peer_guard + Sovereign Island check) ---
        if path == "/v1/organ" or path.startswith("/v1/organ/"):
            hdr_ci_o = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            is_local_o = _is_trusted_operator_host(hdr_ci_o.get("host") or "", client_ip=client_ip)
            tok_o = hdr_ci_o.get("x-chimera-peer-auth") or hdr_ci_o.get("authorization")
            if not is_local_o:
                if self.mycelium.mode != "federated":
                    return 403, {"ok": False, "error": f"sovereign_{self.mycelium.mode}_blocked"}
                if tok_o and not self.mycelium.verify_peer_auth(tok_o, is_loopback=False):
                    return 403, {"ok": False, "error": "organ_peer_auth_denied"}
            org = self.kioxia_organ
            if path in ("/v1/organ", "/v1/organ/status"):
                return 200, org.status()
            if path == "/v1/organ/blackbox/verify":
                return 200, org.dispatch("blackbox_verify")
            if path == "/v1/organ/gene-bank/best":
                return 200, org.dispatch("gene_best_ancestor")
            if path == "/v1/organ/cartridges":
                return 200, {"ok": True, "cartridges": org.cartridges.list_cartridges()}
            if path == "/v1/organ/holo/verify":
                sid = (qs.get("snap_id") or [None])[0]
                return 200, org.dispatch("holo_verify", snap_id=sid)
            if path == "/v1/organ/holo/remote-shard":
                sid = (qs.get("snap_id") or [""])[0]
                sidx = int((qs.get("shard_idx") or ["2"])[0])
                res_rs = org.dispatch("holo_fetch_shard", snap_id=sid, shard_idx=sidx)
                return (200 if res_rs.get("ok") else 404), res_rs
            if path == "/v1/organ/node-fingerprint":
                return 200, org.dispatch("node_fingerprint")
            if path == "/v1/organ/local-harvest":
                lim_h = int((qs.get("max_items") or ["64"])[0])
                return 200, org.dispatch("local_harvest", max_items=lim_h)
            if path == "/v1/organ/seal/latest":
                res_sl = org.dispatch("seal_latest")
                return (200 if res_sl.get("ok") else 404), res_sl
            if path == "/v1/organ/memory-immortal":
                return 200, org.dispatch("memory_immortal")
            return 404, {"ok": False, "error": f"unknown_organ_route:{path}"}

        # --- CHIMERA-MYCELIUM (3-Node Sovereign Mesh & Federation/Island Switch) GET routes ---
        if path == "/v1/topology" or path.startswith("/v1/topology/"):
            mm = self.mycelium
            hdr_ci = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            is_local_host = _is_trusted_operator_host(hdr_ci.get("host") or "", client_ip=client_ip)
            tok = hdr_ci.get("x-chimera-peer-auth") or hdr_ci.get("authorization")
            if path == "/v1/topology/spore/download":
                if not is_local_host and not mm.verify_peer_auth(tok, is_loopback=False):
                    # Allow read-only sanitized spore pulls in federated mode or when peer auth matches
                    if mm.mode != "federated":
                        return 403, {"ok": False, "error": f"sovereign_{mm.mode}_blocked"}
                res_s = mm.export_spore_b64()
                return (200 if res_s.get("ok") else int(res_s.get("status") or 404)), res_s
            if not is_local_host and not mm.verify_peer_auth(tok, is_loopback=False):
                return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
            if path in ("/v1/topology", "/v1/topology/status"):
                return 200, mm.status()
            if path == "/v1/topology/peers":
                return 200, {"ok": True, "mode": mm.mode, "peers": mm.list_peers()}
            if path == "/v1/topology/probe":
                to_s = float((qs.get("timeout_s") or ["2.5"])[0])
                return 200, mm.probe_mesh(timeout_s=to_s)
            if path == "/v1/topology/solar-plan":
                wl = (qs.get("workload") or ["heavy_test"])[0]
                act_u = (qs.get("user_active") or ["1"])[0].lower() not in ("0", "false", "no")
                ref = (qs.get("refresh") or ["0"])[0].lower() in ("1", "true", "yes")
                return 200, mm.plan_solar_shift(workload=wl, local_user_active=act_u, refresh_probe=ref)
            if path == "/v1/topology/teleport/export":
                return 200, mm.export_teleport_capsule()
            return 404, {"ok": False, "error": f"unknown_topology_route:{path}"}

        # --- CHIMERA-HYPERION (6-Organ 3-Node Evolutionary Fabric) GET routes ---
        if path == "/v1/hyperion" or path.startswith("/v1/hyperion/"):
            hy = self.hyperion
            mm = self.mycelium
            hdr_ci = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            is_local_host = _is_trusted_operator_host(hdr_ci.get("host") or "", client_ip=client_ip)
            tok = hdr_ci.get("x-chimera-peer-auth") or hdr_ci.get("authorization")
            if path == "/v1/hyperion/immune/pack":
                if not is_local_host and not mm.verify_peer_auth(tok, is_loopback=False):
                    if mm.mode != "federated":
                        return 403, {"ok": False, "error": f"sovereign_{mm.mode}_blocked"}
                res_im = hy.immune_export_pack()
                return (200 if res_im.get("ok") else int(res_im.get("status") or 403)), res_im
            if not is_local_host and not mm.verify_peer_auth(tok, is_loopback=False):
                return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
            if path in ("/v1/hyperion", "/v1/hyperion/status"):
                return 200, hy.status()
            if path == "/v1/hyperion/cas/stats":
                return 200, hy.cas_stats()
            if path == "/v1/hyperion/cas/get":
                dg = (qs.get("digest") or [""])[0]
                fb = (qs.get("peer") or [""])[0]
                res_c = hy.cas_get(digest=dg, fallback_peer=fb, include_data=True)
                return (200 if res_c.get("ok") else int(res_c.get("status") or 404)), res_c
            if path == "/v1/hyperion/hydra/probe":
                tu = (qs.get("test_url") or [""])[0]
                al = (qs.get("allow_loopback") or ["0"])[0].lower() in ("1", "true", "yes")
                res_hp = hy.hydra_probe_local(test_url=tu, allow_loopback=al)
                return (200 if res_hp.get("ok") else int(res_hp.get("status") or 400)), res_hp
            if path == "/v1/hyperion/hydra/grid":
                tu = (qs.get("test_url") or [""])[0]
                al = (qs.get("allow_loopback") or ["0"])[0].lower() in ("1", "true", "yes")
                return 200, hy.hydra_probe_grid(test_url=tu, allow_loopback=al)
            if path == "/v1/hyperion/benchmark":
                rp = (qs.get("repo_dir") or [""])[0]
                return 200, hy.benchmark_all_six(repo_dir=rp)
            return 404, {"ok": False, "error": f"unknown_hyperion_route:{path}"}

        # --- CHIMERA SILICON NECROMANCY & BAR0/PTX FABRIC GET routes ---
        if path == "/v1/silicon" or path.startswith("/v1/silicon/"):
            sf = self.silicon_fabric
            mm = self.mycelium
            hdr_ci_s = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            is_local_s = _is_trusted_operator_host(hdr_ci_s.get("host") or "", client_ip=client_ip)
            tok_s = hdr_ci_s.get("x-chimera-peer-auth") or hdr_ci_s.get("authorization")
            if path == "/v1/silicon/honeypot":
                return 200, sf.dispatch(
                    "honeypot",
                    cmd=(qs.get("cmd") or ["nvidia-smi"])[0],
                    caller=(qs.get("caller") or ["http_probe"])[0],
                    mint_repeller=not is_local_s,
                )
            if not is_local_s and not mm.verify_peer_auth(tok_s, is_loopback=False):
                return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
            if path in ("/v1/silicon", "/v1/silicon/status"):
                return 200, sf.status()
            if path == "/v1/silicon/dna":
                return 200, sf.dispatch("dna")
            if path == "/v1/silicon/reflex":
                return 200, sf.dispatch("reflex")
            if path.startswith("/v1/silicon/stream/"):
                if getattr(self, "_silicon_exocortex", None) is None:
                    from .silicon_stream import SiliconExocortexEngine

                    self._silicon_exocortex = SiliconExocortexEngine(node_name=mm.node_name)
                if path == "/v1/silicon/stream/status":
                    return 200, self._silicon_exocortex.status()
                if path == "/v1/silicon/stream/blob":
                    bkey = (qs.get("key") or [""])[0]
                    res_b = self._silicon_exocortex.blob_get(bkey)
                    return (200 if res_b.get("ok") else 404), res_b
            return 404, {"ok": False, "error": f"unknown_silicon_route:{path}"}

        # --- CHIMERA WINDOWS AGENT TURBO EXOSKELETON (S1-S4 lazy routes, 0 B boot RSS) ---
        if path.startswith("/v1/turbo/"):
            mm = self.mycelium
            hdr_ci_t = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            is_local_t = _is_trusted_operator_host(hdr_ci_t.get("host") or "", client_ip=client_ip)
            tok_t = hdr_ci_t.get("x-chimera-peer-auth") or hdr_ci_t.get("authorization")
            if not is_local_t and not mm.verify_peer_auth(tok_t, is_loopback=False):
                return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
            if path == "/v1/turbo/status":
                from .win_agent_turbo import CrossAgentBrain, get_windows_commit_telemetry
                from .warm_worker_pool import get_warm_worker_pool
                vram_st: dict[str, Any] = {"loaded": False}
                if getattr(self, "_vram_agent_index", None) is not None:
                    vram_st = self._vram_agent_index.status()
                return 200, {
                    "ok": True,
                    "commit": get_windows_commit_telemetry(),
                    "warm_pool": get_warm_worker_pool().stats(),
                    "cross_agent_crystal": CrossAgentBrain().read_crystal(),
                    "vram_index": vram_st,
                }
            if path == "/v1/turbo/crystal":
                from .win_agent_turbo import CrossAgentBrain
                return 200, {"ok": True, "crystal": CrossAgentBrain().read_crystal()}
            if path == "/v1/turbo/swarm/status":
                from .swarm_concurrency import get_swarm_concurrency_hub
                return 200, get_swarm_concurrency_hub().status()
            if path in ("/v1/turbo/vram/status", "/v1/turbo/vram-status"):
                from .vram_live_twin import get_vram_live_twin
                return 200, get_vram_live_twin().status()
            return 404, {"ok": False, "error": f"unknown_turbo_route:{path}"}

        # --- CHIMERA S6-S12 GET routes (lazy, 0 B boot RSS) ---
        if (
            path.startswith("/v1/autopoiesis/")
            or path.startswith("/v1/tquota/")
            or path.startswith("/v1/agy/")
            or path.startswith("/v1/ssd/")
            or path.startswith("/v1/retrieval/")
            or path.startswith("/v1/autonomy/")
            or path.startswith("/v1/exoskeleton/")
        ):
            mm = self.mycelium
            hdr_ci_a = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            is_local_a = _is_trusted_operator_host(hdr_ci_a.get("host") or "", client_ip=client_ip)
            tok_a = hdr_ci_a.get("x-chimera-peer-auth") or hdr_ci_a.get("authorization")
            from .peer_guard import verify_peer_auth as _pg_verify_peer_auth
            _pg_ok_a = bool(tok_a) and _pg_verify_peer_auth(tok_a)
            if not is_local_a and not _pg_ok_a and not mm.verify_peer_auth(tok_a, is_loopback=False):
                return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
            if path == "/v1/autopoiesis/deck":
                from .autopoiesis_engine import get_autopoiesis_hub
                do_probe = (qs.get("probe") or ["0"])[0].lower() in ("1", "true", "yes")
                return 200, get_autopoiesis_hub().build_sovereign_deck(
                    vram_index=getattr(self, "_vram_agent_index", None),
                    probe_tquota=do_probe,
                )
            if path == "/v1/autopoiesis/morph":
                from .autopoiesis_engine import get_autopoiesis_hub
                return 200, {"ok": True, "morph": get_autopoiesis_hub().morph.status()}
            if path == "/v1/autopoiesis/proposals":
                from .autopoiesis_engine import get_autopoiesis_hub
                return 200, {"ok": True, **get_autopoiesis_hub().darwin_loop.list_proposals()}
            if path == "/v1/tquota/status":
                from .tquota_outer_ring import get_tquota_outer_hub
                return 200, get_tquota_outer_hub().status()
            if path == "/v1/tquota/savings":
                from .tquota_outer_ring import get_tquota_outer_hub
                return 200, get_tquota_outer_hub().savings_report()
            if path == "/v1/agy/quota-slayer":
                from ..omega_spine.agy_quota_slayer import get_agy_quota_slayer
                return 200, get_agy_quota_slayer().status()
            if path == "/v1/ssd/status":
                from .ssd_immortality import get_ssd_immortality_hub
                inc_m = (qs.get("mirage") or ["1"])[0].lower() not in ("0", "false", "no")
                return 200, get_ssd_immortality_hub().status(include_mirage=inc_m, apply_guillotine=False)
            if path == "/v1/ssd/io":
                from .ssd_immortality import get_ssd_immortality_hub
                return 200, get_ssd_immortality_hub().watchdog.poll()
            if path == "/v1/ssd/mirage":
                from .ssd_immortality import get_ssd_immortality_hub
                inc_c = (qs.get("chrome") or ["1"])[0].lower() not in ("0", "false", "no")
                return 200, get_ssd_immortality_hub().mirage.audit(include_chrome=inc_c)
            if path == "/v1/retrieval/status":
                from .mesh_retrieval_fabric import get_mesh_retrieval_fabric
                return 200, get_mesh_retrieval_fabric().status()
            if path == "/v1/retrieval/l2/web-get":
                from .mesh_retrieval_fabric import get_mesh_retrieval_fabric
                u_q = (qs.get("url") or [""])[0]
                hit = get_mesh_retrieval_fabric().l2.get_web_doc(u_q)
                if hit is None:
                    return 200, {"ok": True, "cache_hit": False, "url": u_q}
                return 200, hit
            if path == "/v1/autonomy/status":
                from .autonomy_ladder import get_autonomy_ladder_hub
                return 200, get_autonomy_ladder_hub().status()
            if path == "/v1/autonomy/reflex/list":
                from ..omega_spine.reflex_autonomy import get_reflex_autonomy_hub
                return 200, get_reflex_autonomy_hub().reflex.list_macros()
            if path == "/v1/autonomy/frames":
                from .autonomy_ladder import get_autonomy_ladder_hub
                fid_q = (qs.get("frame_id") or [""])[0]
                hub_a = get_autonomy_ladder_hub()
                return 200, (hub_a.frames.read_frame(fid_q) if fid_q else hub_a.frames.status())
            if path == "/v1/exoskeleton/status":
                from .screensaver_darwin import get_screensaver_darwin
                from .speculative_zygote import get_speculative_executor
                from .time_travel_cow import get_time_travel_workspace
                from .win_named_pipe_ipc import _GLOBAL_PIPE_SERVER
                return 200, {
                    "ok": True,
                    "schema": "chimera.exoskeleton.v1",
                    "speculative_zygote": get_speculative_executor().status(),
                    "time_travel": get_time_travel_workspace().status(),
                    "named_pipe_ipc": (_GLOBAL_PIPE_SERVER.status() if _GLOBAL_PIPE_SERVER is not None else {"running": False}),
                    "screensaver_darwin": get_screensaver_darwin().status(),
                }
            if path == "/v1/tquota/probe":
                from .tquota_outer_ring import get_tquota_outer_hub
                return 200, get_tquota_outer_hub().mesh_pool.probe_all_fast(timeout_s=2.0)
            if path == "/v1/tquota/diet-recall":
                from .tquota_outer_ring import get_tquota_outer_hub
                ref_id = (qs.get("ref") or [""])[0]
                raw_txt = get_tquota_outer_hub().diet.recall_raw(ref_id)
                if raw_txt is None:
                    return 404, {"ok": False, "error": "diet_ref_not_found"}
                return 200, {"ok": True, "ref": ref_id, "raw": raw_txt}
            return 404, {"ok": False, "error": f"unknown_s6_route:{path}"}

        # --- CHIMERA UNIVERSAL APP-ORGAN HARNESS (CLI-Anything++) GET routes ---
        if path == "/v1/harness" or path.startswith("/v1/harness/"):
            ah = self.app_harness
            mm = self.mycelium
            hdr_ci_h = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            is_local_h = _is_trusted_operator_host(hdr_ci_h.get("host") or "", client_ip=client_ip)
            tok_h = hdr_ci_h.get("x-chimera-peer-auth") or hdr_ci_h.get("authorization")
            if not is_local_h and not mm.verify_peer_auth(tok_h, is_loopback=False):
                return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
            if path in ("/v1/harness", "/v1/harness/status"):
                return 200, ah.status()
            if path == "/v1/harness/discover":
                idx_k = (qs.get("index_kioxia") or ["0"])[0].lower() in ("1", "true", "yes")
                return 200, ah.discover_organs(index_kioxia=idx_k)
            if path == "/v1/harness/macros":
                return 200, ah.list_macros()
            if path == "/v1/harness/history":
                sid = (qs.get("session_id") or ["default"])[0]
                return 200, ah.history(sid)
            return 404, {"ok": False, "error": f"unknown_harness_route:{path}"}

        # --- CHIMERA CHRONO-MNEMOSYNE (Mem0++ Zero-LLM Bi-Temporal Graph) GET routes ---
        if path == "/v1/memory" or path.startswith("/v1/memory/"):
            cg = self.chrono_memory
            mm = self.mycelium
            hdr_ci_m = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            is_local_m = _is_trusted_operator_host(hdr_ci_m.get("host") or "", client_ip=client_ip)
            tok_m = hdr_ci_m.get("x-chimera-peer-auth") or hdr_ci_m.get("authorization")
            if not is_local_m and not mm.verify_peer_auth(tok_m, is_loopback=False):
                return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
            if path in ("/v1/memory", "/v1/memory/status"):
                return 200, cg.status()
            if path == "/v1/memory/recall":
                q_str = (qs.get("q") or qs.get("query") or [""])[0]
                return 200, cg.recall(
                    q_str,
                    repo=(qs.get("repo") or [""])[0],
                    scope_user=(qs.get("user") or [None])[0],
                    scope_agent=(qs.get("agent") or [None])[0],
                    scope_session=(qs.get("session") or [None])[0],
                    as_of=(qs.get("as_of") or [None])[0],
                    include_history=(qs.get("include_history") or ["0"])[0].lower() in ("1", "true", "yes"),
                    top_k=int((qs.get("top_k") or ["8"])[0]),
                )
            if path == "/v1/memory/timeline":
                ent = (qs.get("entity") or [""])[0]
                res_tl = cg.timeline(ent, repo=(qs.get("repo") or [""])[0], scope_user=(qs.get("user") or [None])[0])
                return (200 if res_tl.get("ok") else 400), res_tl
            if path == "/v1/memory/shifts":
                shs = cg.rule_shift_whisper(
                    (qs.get("repo") or [""])[0],
                    file_path=(qs.get("file_path") or [""])[0],
                    symbol=(qs.get("symbol") or [""])[0],
                    query_text=(qs.get("q") or [""])[0],
                    window_hours=float((qs.get("window_hours") or ["168"])[0]),
                    limit=int((qs.get("limit") or ["12"])[0]),
                )
                return 200, {"ok": True, "rule_shifts": shs, "count": len(shs)}
            if path == "/v1/memory/spore":
                since = float((qs.get("since_ts") or ["0"])[0])
                return 200, cg.export_spore(since_ts=since)
            return 404, {"ok": False, "error": f"unknown_memory_route:{path}"}

        # --- CHIMERA HOST-UPGRADE (Strictly Lazy 0-B Boot RSS Unified Control Plane) GET routes ---
        if path in ("/v1/host_upgrade", "/v1/host-upgrade") or path.startswith(("/v1/host_upgrade/", "/v1/host-upgrade/")):
            mm = self.mycelium
            hdr_ci_hu = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            is_local_hu = _is_trusted_operator_host(hdr_ci_hu.get("host") or "", client_ip=client_ip)
            tok_hu = hdr_ci_hu.get("x-chimera-peer-auth") or hdr_ci_hu.get("authorization")
            if not is_local_hu and not mm.verify_peer_auth(tok_hu, is_loopback=False):
                return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
            from .host_upgrade_api import handle_host_upgrade_get

            return handle_host_upgrade_get(self, path, qs)

        # --- CHIMERA KERNEL-EXORCIST (7-Pillar OS Rescue & Multi-Agent Governor) GET routes ---
        if path == "/v1/exorcist" or path.startswith("/v1/exorcist/"):
            ke = self.kernel_exorcist
            mm = self.mycelium
            hdr_ci_e = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            is_local_e = _is_trusted_operator_host(hdr_ci_e.get("host") or "", client_ip=client_ip)
            tok_e = hdr_ci_e.get("x-chimera-peer-auth") or hdr_ci_e.get("authorization")
            if not is_local_e and not mm.verify_peer_auth(tok_e, is_loopback=False):
                return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
            if path in ("/v1/exorcist", "/v1/exorcist/status"):
                return 200, ke.status()
            if path == "/v1/exorcist/handles":
                thr = int((qs.get("threshold") or ["3000"])[0])
                return 200, ke.audit_handles(handle_threshold=thr)
            if path == "/v1/exorcist/win32":
                return 200, ke.win32_native_snapshot()
            if path == "/v1/exorcist/hdd-hotspots":
                dr = (qs.get("root") or [""])[0] or None
                return 200, ke.scan_hdd_hotspots(dev_root=dr)
            if path == "/v1/exorcist/admission":
                return 200, {"ok": True, **ke.admission.status()}
            return 404, {"ok": False, "error": f"unknown_exorcist_route:{path}"}

        # --- CHIMERA APEX-SYMBIONT (6-Pillar Immune / Shadow-Twin / Phoenix / Organ / Thermal / Hive Broker) GET routes ---
        if path == "/v1/apex" or path.startswith("/v1/apex/"):
            apx = self.apex_symbiont
            mm = self.mycelium
            hdr_ci_a = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            is_local_a = _is_trusted_operator_host(hdr_ci_a.get("host") or "", client_ip=client_ip)
            tok_a = hdr_ci_a.get("x-chimera-peer-auth") or hdr_ci_a.get("authorization")
            from .peer_guard import verify_peer_auth as _pg_verify_peer_auth
            _pg_ok_a = bool(tok_a) and _pg_verify_peer_auth(tok_a)
            if not is_local_a and not _pg_ok_a and not mm.verify_peer_auth(tok_a, is_loopback=False):
                return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
            if path in ("/v1/apex", "/v1/apex/status"):
                return 200, apx.status()
            if path == "/v1/apex/ttl":
                return 200, apx.immune.record_and_predict_ttl()
            if path == "/v1/apex/autopsy":
                pid_q = int((qs.get("pid") or [str(os.getpid())])[0])
                smp_q = float((qs.get("sample_s") or ["0"])[0])
                return 200, apx.immune.autopsy_pid(pid_q, sample_s=smp_q)
            if path == "/v1/apex/watch-vaccine":
                r_q = (qs.get("root") or [""])[0]
                return 200, apx.immune.scan_watch_storm_repos(roots=[r_q] if r_q else None, apply=False)
            if path == "/v1/apex/shadow/status":
                return 200, {"ok": True, **apx.shadow.status()}
            if path == "/v1/apex/phoenix/capsules":
                return 200, {"ok": True, "capsules": apx.phoenix.list_capsules()}
            if path == "/v1/apex/organs":
                return 200, {"ok": True, "organs": apx.organs.list_organs()}
            if path == "/v1/apex/thermal/heat-map":
                r_q = (qs.get("root") or [""])[0]
                return 200, apx.thermal.scan_io_heat_map(roots=[r_q] if r_q else None)
            if path == "/v1/apex/radar":
                return 200, apx.broker.radar_status()
            if path == "/v1/apex/antibodies":
                q_a = (qs.get("q") or [""])[0]
                lim_a = int((qs.get("limit") or ["12"])[0])
                return 200, apx.broker.recall_pain_antibodies(query=q_a, limit=lim_a)
            return 404, {"ok": False, "error": f"unknown_apex_route:{path}"}

        # --- CHIMERA-NCM (Next-Concept Modeling Waves 1-3, 0 B boot RSS) GET routes ---
        if path == "/v1/ncm" or path.startswith("/v1/ncm/"):
            if not self._cartridge_enabled.get("ncm", True):
                return 503, {"error": "cartridge_disabled:ncm"}
            nc = self.ncm
            if path in ("/v1/ncm", "/v1/ncm/status"):
                return 200, nc.status()
            if path == "/v1/ncm/abi":
                return 200, nc.open_abi_manifest(anchor_url=self.anchor_url)
            if path == "/v1/ncm/pyramid":
                repo_q = (qs.get("repo") or ["."])[0]
                lvl_q = int((qs.get("max_level") or ["1"])[0])
                maxf_q = int((qs.get("max_files") or ["20"])[0])
                sub_q = (qs.get("subdir") or [""])[0]
                return 200, nc.dispatch("pyramid_survey", repo=repo_q, max_level=lvl_q, max_files=maxf_q, subdir=sub_q)
            if path == "/v1/ncm/macro-swarm":
                return 200, nc.dispatch("macro_swarm_status")
            if path == "/v1/ncm/adaptive":
                return 200, nc.adaptive.status()
            if path == "/v1/ncm/artillery":
                return 200, nc.dispatch("artillery_status")
            return 404, {"ok": False, "error": f"unknown_ncm_route:{path}"}

        # --- CHIMERA-FRONTIER (Parts XXXII + XXXIII, 0 B boot RSS) GET routes ---
        if path == "/v1/frontier" or path.startswith("/v1/frontier/"):
            if not self._cartridge_enabled.get("frontier", True):
                return 503, {"error": "cartridge_disabled:frontier"}
            fr = self.frontier
            if path in ("/v1/frontier", "/v1/frontier/status"):
                return 200, fr.status()
            if path == "/v1/frontier/abi":
                return 200, fr.open_abi_manifest(anchor_url=self.anchor_url)
            if path == "/v1/frontier/activation":
                return 200, fr.activation_status()
            if path == "/v1/frontier/evaluate":
                return 200, fr.run_full_before_after_evaluation()
            if path in ("/v1/frontier/tala", "/v1/frontier/tala/status"):
                from .frontier.engine import PART_38_ACTIONS

                st = fr.status()
                return 200, {
                    "ok": True,
                    "part": "XXXVIII_CHIMERA_TALA",
                    "promotion": st.get("lab_extensions", {}).get("XXXVIII", {}).get("promotion", "shadow_ready"),
                    "subsystems": 7,
                    "actions": list(PART_38_ACTIONS),
                    "auto_activated": False,
                    "lazy_boot_rss": True,
                }
            return 404, {"ok": False, "error": f"unknown_frontier_route:{path}"}

        # --- v20 CHIMERA-COSMOS GET routes ---
        if path == "/v1/cosmos/status":
            return 200, self.cosmos.status()
        if path == "/v1/cosmos/omni/get":
            key = (qs.get("key") or [""])[0]
            ns = (qs.get("namespace") or ["global"])[0]
            asof_raw = (qs.get("as_of_seq") or [""])[0]
            asof = int(asof_raw) if asof_raw.isdigit() else None
            return 200, self.cosmos.omni.get(key, namespace=ns, as_of_seq=asof)
        if path == "/v1/cosmos/omni/search":
            q = (qs.get("q") or [""])[0]
            ns = (qs.get("namespace") or ["global"])[0]
            return 200, self.cosmos.omni.search(q, namespace=ns)
        if path == "/v1/cosmos/genesis/seed":
            return 200, self.cosmos.export_genesis_seed()
        if path == "/v1/cosmos/genesis/assimilate":
            return 200, self.cosmos.assimilate_profile()

        # --- v21 CHIMERA-OMEGA ENTITY GET routes ---
        if path == "/v1/omega/status":
            return 200, self.omega.status()
        if path == "/v1/omega/gravity":
            return 200, self.omega.omega_gravity_status()

        # --- CHIMERA-BIOS Open Ecosystem Soul GET routes (100% lazy-loaded, 0 B boot RSS) ---
        if path == "/v1/bios" or path.startswith("/v1/bios/"):
            if not self._cartridge_enabled.get("bios", True):
                return 503, {"error": "cartridge_disabled:bios"}
            if path in ("/v1/bios", "/v1/bios/status"):
                return 200, self.bios.status()
            if path == "/v1/bios/abi":
                return 200, self.bios.open_abi_manifest(anchor_url=self.anchor_url)
            if path == "/v1/bios/hormones":
                return 200, self.bios.hormones()
            if path == "/v1/bios/autophagy":
                return 200, self.bios.autophagy_dispatch(action="status")
            if path == "/v1/bios/parasite/status":
                return 200, self.bios.parasite_status()
            if path == "/v1/bios/ganglia":
                return 200, self.bios.ganglia_status()
            if path == "/v1/bios/pheromone":
                repo_q = (qs.get("repo") or ["."])[0]
                rel_q = (qs.get("rel_path") or qs.get("path") or [""])[0]
                max_tok_raw = (qs.get("max_tokens") or ["40"])[0]
                max_tok = int(max_tok_raw) if max_tok_raw.isdigit() else 40
                return 200, self.bios.pheromone(repo=repo_q, rel_path=rel_q, max_tokens=max_tok)
            if path == "/v1/bios/umwelt":
                return 200, self.bios.umwelt_dispatch(action="status")
            if path == "/v1/bios/hgt":
                tag_q = (qs.get("tag") or [""])[0].strip() or None
                return 200, self.bios.hgt_dispatch(action="list", payload={"tag": tag_q})
            if path == "/v1/bios/spores":
                return 200, self.bios.spores_list()
            if path == "/v1/bios/soul":
                q_s = (qs.get("query") or qs.get("q") or [""])[0]
                mdl = (qs.get("target_model") or qs.get("model") or ["any"])[0]
                mt_raw = (qs.get("max_tokens") or ["500"])[0]
                mt = int(mt_raw) if mt_raw.isdigit() else 500
                return 200, self.bios.soul_capsule(query=q_s, target_model=mdl, max_tokens=mt)
            if path == "/v1/bios/sync/bundle":
                me_raw = (qs.get("max_events") or ["32"])[0]
                ma_raw = (qs.get("max_alarms") or ["16"])[0]
                ms_raw = (qs.get("max_scars") or ["16"])[0]
                return 200, self.bios.export_sync_bundle(
                    max_events=int(me_raw) if me_raw.isdigit() else 32,
                    max_alarms=int(ma_raw) if ma_raw.isdigit() else 16,
                    max_scars=int(ms_raw) if ms_raw.isdigit() else 16,
                )

        return None

    def handle_post(
        self,
        parsed: urllib.parse.ParseResult,
        raw_body: bytes,
        headers: Any,
        client_ip: str | None = None,
    ) -> tuple[int, dict[str, Any]] | None:
        path = parsed.path
        if not path.startswith("/v1/"):
            return None
        is_cooperative = path in ("/v1/egress/cooldowns", "/v1/egress/fetch")
        if is_cooperative or path in ("/v1/evolution/scientist/dispatch", "/v1/evolution/stability/dispatch"):
            denied = self._admit_operator_route(headers, client_ip)
            if denied is not None:
                return denied
        try:
            body = json.loads(raw_body.decode("utf-8") or "{}")
            if not isinstance(body, dict):
                return 400, {"error": "json_object_required"}
        except Exception:
            return 400, {"error": "invalid_json"}

        if path == "/v1/infra/checkpoint":
            from .infra_shield import wal_auto_checkpoint

            min_kb = int(body.get("min_wal_kb") or 1024)
            return 200, wal_auto_checkpoint(min_wal_bytes=max(0, min_kb) * 1024)

        if path == "/v1/infra/ring/append":
            from .infra_shield import TelemetryRing

            ev = body.get("event") if isinstance(body.get("event"), dict) else body
            with self._engine_lock:
                if self._engines_closed:
                    raise RuntimeError("substrate_closed")
                if self._telemetry_ring is None:
                    ring_dir = Path(self.daemon.ops_dir) if self.ephemeral else (Path.home() / ".chimera")
                    self._telemetry_ring = TelemetryRing(ring_dir / "telemetry.ring")
                seq = self._telemetry_ring.append(dict(ev))
                return 200, {"ok": True, "seq": seq}

        if path == "/v1/evolution/scientist/dispatch":
            from .scientist_engine import ChimeraScientistEngine, SCIENTIST_ACTIONS

            sci_act = str(body.get("action") or "status").strip().lower()
            if sci_act not in SCIENTIST_ACTIONS:
                return 400, {"ok": False, "error": f"unknown_scientist_action:{sci_act}", "allowed": list(SCIENTIST_ACTIONS)}
            ops_p = Path(self.daemon.ops_dir)
            ch_dir = ops_p if self.ephemeral else None
            repo_root = Path(__file__).resolve().parents[2]
            sci_params = dict(body.get("params") or {}) if isinstance(body.get("params"), dict) else {}
            sci_params.pop("chimera_home", None)
            sci_params.pop("ops_dir", None)
            eng = ChimeraScientistEngine(repo_root=repo_root, chimera_home=ch_dir, ops_dir=ops_p)
            res = eng.dispatch(sci_act, **sci_params)
            return (200 if res.get("ok") else 422), res

        if path == "/v1/evolution/stability/dispatch":
            from .stability_core import ChimeraStabilityCore, STABILITY_ACTIONS

            stb_act = str(body.get("action") or "status").strip().lower()
            if stb_act not in STABILITY_ACTIONS:
                return 400, {"ok": False, "error": f"unknown_stability_action:{stb_act}", "allowed": list(STABILITY_ACTIONS)}
            ops_p = Path(self.daemon.ops_dir)
            ch_dir = ops_p if self.ephemeral else None
            repo_root = Path(__file__).resolve().parents[2]
            stb_params = dict(body.get("params") or {}) if isinstance(body.get("params"), dict) else {}
            stb_params.pop("chimera_home", None)
            res = ChimeraStabilityCore(repo_root=repo_root, chimera_home=ch_dir).dispatch(stb_act, **stb_params)
            return (200 if res.get("ok") else 422), res

        if path.startswith("/v1/evolution/"):
            from . import organism_evolution as _evo

            ops_p = Path(self.daemon.ops_dir)
            if path == "/v1/evolution/metabolic/hibernate":
                return 200, _evo.apply_metabolic_hibernation(
                    ops_dir=ops_p, dry_run=bool(body.get("dry_run", True))
                )
            if path == "/v1/evolution/metabolic/wake":
                cname = str(body.get("cartridge") or "").strip()
                if not cname:
                    return 400, {"ok": False, "error": "cartridge_required"}
                return 200, _evo.wake_hibernated_cartridge(cname)
            if path == "/v1/evolution/reflex/observe":
                op = str(body.get("op") or "").strip()
                if not op:
                    return 400, {"ok": False, "error": "op_required"}
                return 200, _evo.SpinalReflexCompiler().observe(op, str(body.get("target") or ""))
            if path == "/v1/evolution/reflex/run":
                rid = str(body.get("reflex_id") or "").strip()
                if not rid:
                    return 400, {"ok": False, "error": "reflex_id_required"}
                res = _evo.SpinalReflexCompiler().execute(rid, daemon=self.daemon, ops_dir=ops_p)
                return (200 if res.get("ok") else 404), res
            if path == "/v1/evolution/sidecar/wal-heal":
                min_kb = int(body.get("min_wal_kb") or 512)
                return 200, _evo.heal_attached_app_wals(ops_dir=ops_p, min_wal_bytes=max(0, min_kb) * 1024)
            if path == "/v1/evolution/immunity/sync":
                if "payload" in body and "signature" in body:
                    return _evo.ingest_signed_immune_packet(body)
                return 200, _evo.gossip_exchange_with_peer(
                    peer_url=str(body.get("peer_url") or ""),
                    daemon=self.daemon,
                    ops_dir=ops_p,
                )
            if path == "/v1/evolution/shadow/surgery":
                return 200, _evo.run_shadow_surgery(
                    shim_listen_url=str(body.get("shim_listen_url") or ""),
                    shim_admin_url=str(body.get("shim_admin_url") or ""),
                    green_addr=str(body.get("green_addr") or ""),
                    sample_paths=body.get("sample_paths"),
                    auto_swap=bool(body.get("auto_swap", False)),
                    rst_count=int(body.get("rst_count") or 20),
                )
            return 404, {"ok": False, "error": f"unknown_evolution_route:{path}"}

        if path.startswith("/v1/breakthrough/"):
            from . import breakthrough_core as _bt

            env_ch = os.environ.get("CHIMERA_HOME", "").strip()
            ch_arg = Path(env_ch).expanduser() if env_ch else None
            ch = _bt._chimera_home(ch_arg)

            if path == "/v1/breakthrough/scars/record":
                scar_path = str(body.get("path") or "").strip()
                if not scar_path:
                    return 400, {"ok": False, "error": "path_required"}
                meth = str(body.get("method") or "GET").strip().upper() or "GET"
                try:
                    status_code = int(body.get("status") if body.get("status") is not None else 500)
                except (TypeError, ValueError):
                    return 400, {"ok": False, "error": "invalid_status"}
                source = str(body.get("source") or "api")
                detail = str(body.get("detail") or "")
                return 200, _bt.record_auto_scar(
                    meth,
                    scar_path,
                    status_code,
                    source=source,
                    chimera_home=ch,
                    detail=detail,
                )

            if path == "/v1/breakthrough/spore/converge":
                sp = ch / "peer.secret"
                secret = sp.read_bytes().strip() if sp.is_file() else b""
                if not secret:
                    return 403, {"ok": False, "error": "missing_peer_secret"}
                epoch = str(body.get("epoch") or body.get("expected_epoch") or "").strip()
                signature = str(body.get("signature") or "").strip()
                tar_b64 = str(body.get("tar_gz_b64") or body.get("bundle_b64") or "").strip()
                if not epoch or not signature or not tar_b64:
                    return 400, {"ok": False, "error": "epoch_signature_and_tar_gz_b64_required"}
                try:
                    tar_bytes = base64.b64decode(tar_b64, validate=True)
                except Exception:
                    return 400, {"ok": False, "error": "invalid_tar_gz_b64"}
                if os.environ.get("CHIMERA_RELEASES_ROOT", "").strip():
                    rel_root = Path(os.environ["CHIMERA_RELEASES_ROOT"]).expanduser()
                elif self.ephemeral or ch_arg is not None:
                    rel_root = ch / "releases"
                else:
                    rel_root = _bt._default_releases_root(None)
                try:
                    staged = _bt.verify_and_stage_release_spore(
                        tar_bytes=tar_bytes,
                        signature=signature,
                        expected_epoch=epoch,
                        releases_root=rel_root,
                        secret=secret,
                    )
                except ValueError as exc:
                    err = str(exc)
                    code = 403 if err in ("invalid_hmac_signature", "missing_signature") else 400
                    return code, {"ok": False, "error": err}
                if "local_epoch" in body:
                    staged["convergence"] = _bt.check_epoch_convergence(body.get("local_epoch"), epoch)
                return 200, staged

            if path == "/v1/breakthrough/snake-shed":
                from .frontier_supervisor import FrontierSupervisor

                listen_u = str(body.get("shim_listen_url") or body.get("listen_addr") or "").strip()
                admin_u = str(body.get("shim_admin_url") or body.get("admin_addr") or "").strip()
                if not listen_u or not admin_u:
                    return 400, {"ok": False, "error": "shim_listen_url_and_shim_admin_url_required"}
                sup = FrontierSupervisor.attach(
                    shim_listen_url=listen_u,
                    shim_admin_url=admin_u,
                    blue_addr=str(body.get("blue_addr") or ""),
                    green_addr=str(body.get("green_addr") or "") or None,
                    chimera_home=ch,
                    scar_dir=body.get("scar_dir"),
                )
                if body.get("rollback"):
                    return 200, sup.rollback(str(body.get("target_backend") or "") or None)
                green_a = str(body.get("green_addr") or "").strip()
                if not green_a:
                    return 400, {"ok": False, "error": "green_addr_required"}
                res = sup.snake_shed_swap(
                    green_addr=green_a,
                    sample_paths=body.get("sample_paths"),
                    auto_swap=bool(body.get("auto_swap", True)),
                    rst_count=int(body.get("rst_count") if body.get("rst_count") is not None else 20),
                    include_live_pain=bool(body.get("include_live_pain", True)),
                    require_chaos=bool(body.get("require_chaos", True)),
                )
                return 200, res

            return 404, {"ok": False, "error": f"unknown_breakthrough_route:{path}"}

        if is_cooperative:
            allowed = self._cooperative_egress_allowlist()
            if not allowed:
                return 403, {"ok": False, "error": "cooperative_allowlist_not_configured"}
            if path == "/v1/egress/cooldowns":
                from .egress_membrane import _cooperative_host

                mapping = body.get("cooldowns")
                if not isinstance(mapping, dict) or len(mapping) > 128:
                    return 400, {"ok": False, "error": "invalid_cooldown_mapping"}
                allowed_hosts = {_cooperative_host(host) for host in allowed} - {None}
                filtered = {host: ttl for host, ttl in mapping.items() if _cooperative_host(host) in allowed_hosts}
                imported = self.egress.import_cooldowns(filtered, max_hosts=128)
                return 200, {"ok": True, "imported": imported, "rejected": len(mapping) - imported,
                             "cooldowns": self.egress.export_cooldowns()}

            url = body.get("url")
            method = str(body.get("method") or "GET").upper()
            req_headers = body.get("headers")
            timeout_s = body.get("timeout_s", 10.0)
            if (not isinstance(url, str) or not 0 < len(url) <= 4096
                    or type(timeout_s) not in (int, float)
                    or (req_headers is not None and (not isinstance(req_headers, dict)
                        or any(not isinstance(k, str) or not isinstance(v, str) for k, v in req_headers.items())))):
                return 400, {"ok": False, "error": "invalid_cooperative_request"}
            result = self.egress.cooperative_fetch(url, method=method, headers=req_headers, timeout_s=timeout_s,
                                                   allowlist=allowed, require_allowlist=True,
                                                   app=str(body.get("app") or "operator")[:64])
            data = result["body"]
            max_body = 64 * 1024
            status = result["status"]
            payload = {"ok": result["ok"], "status": status,
                       "headers": [list(pair) for pair in result.get("headers", ())[:64]],
                       "body_b64": base64.b64encode(data[:max_body]).decode("ascii"),
                       "body_truncated": len(data) > max_body}
            if "error" in result:
                payload["error"] = result["error"]
            return (status if not result["ok"] and status in (400, 403, 429, 502, 503, 504) else 200), payload

        # Preserve the pre-existing in-process default for legacy routes only.
        client_ip = "127.0.0.1" if client_ip is None else client_ip
        if path.startswith("/v1/genesis/") or path == "/v1/intent/submit":
            return self._genesis_request("POST", path, body)

        if sys.platform.startswith("linux") and path.startswith("/v1/agent/"):
            # A forwarded loopback request has the daemon's privileges, not a guest
            # cgroup. Delegate build/test execution to the existing reserved worker.
            needs_guest = path in {"/v1/agent/exec", "/v1/agent/exec-batch", "/v1/agent/commit-verify",
                                   "/v1/agent/atomic-patch", "/v1/agent/mirror-race"}
            if path == "/v1/agent/run-dag":
                steps = body.get("steps") or []
                needs_guest = isinstance(steps, list) and any(
                    isinstance(step, dict) and str(step.get("kind", "")).strip().lower()
                    in {"exec", "verify", "patch"} for step in steps
                )
            if path == "/v1/agent/precog":
                needs_guest = str(body.get("action") or "").strip().lower() in {"watch_start", "notify_save"}
            if needs_guest:
                from .peer_guard import guarded_build_required

                return 409, guarded_build_required()
            if path == "/v1/agent/release-promote":
                action = str(body.get("action") or "status").strip().lower()
                if action == "rollback" or (action == "promote" and body.get("dry_run") is not True):
                    # Only the maintenance rollout switches the serving release on this node.
                    return 409, {"ok": False, "state": "deferred", "error": "release_maintenance_required",
                                 "queue": {"stored": False}}

        if path == "/v1/apps/register":
            entry = self.registry.register_live(body)
            self.daemon.record_flow(
                "control",
                entry["app"],
                self.daemon.config.node_name,
                "APP_ATTACH",
                wire_bytes=len(raw_body),
                elapsed_ms=0.1,
                detail=f"mode={entry['attach_mode']} pid={entry['pid']} qos={entry['qos']}",
                ok=True,
            )
            return 200, {
                "ok": True,
                "entry": entry,
                "anchor_url": self.anchor_url,
                "egress_proxy_url": self.egress.url,
            }

        if path == "/v1/apps/unlink":
            removed = self.registry.unlink_entry(str(body.get("app") or ""))
            return 200, {"ok": True, "removed": removed}

        if path == "/v1/pulse/publish":
            ev = self.pulse.publish(
                topic=str(body.get("topic") or "default"),
                payload=body.get("payload"),
                app=str(body.get("app") or headers.get("X-Chimera-App") or "system"),
                relay=bool(body.get("relay", True)),
                origin_node=body.get("origin_node"),
            )
            return 200, {"ok": True, "event": ev}

        if path == "/v1/pulse/kv":
            key = str(body.get("key") or "").strip()
            if not key:
                return 400, {"error": "missing_key"}
            res = self.pulse.kv_set(
                key=key,
                value=body.get("value"),
                ttl_s=float(body.get("ttl_s") or 0.0),
                app=str(body.get("app") or headers.get("X-Chimera-App") or "system"),
            )
            return 200, res

        if path == "/v1/search/index":
            ns = str(body.get("namespace") or "global")
            did = str(body.get("doc_id") or "")
            txt = str(body.get("text") or "")
            if not did:
                return 400, {"error": "missing_doc_id"}
            return 200, self.search.index_doc(ns, did, txt, meta=body.get("meta") or {})

        if path == "/v1/search":
            return 200, self.search.search(
                query=str(body.get("q") or body.get("query") or ""),
                namespace=str(body.get("namespace") or "global"),
                top_k=int(body.get("top_k") or 10),
            )

        if path == "/v1/blackbox/freeze":
            res = self.blackbox.freeze(
                reason=str(body.get("reason") or "manual_api"),
                app=str(body.get("app") or headers.get("X-Chimera-App") or "system"),
                window_frames=int(body.get("window_frames") or 120),
            )
            return 200, res

        if path in ("/v1/openai/turn/checkpoint", "/v1/openai/turn/finalize", "/v1/openai/turn/rollback"):
            if client_ip not in ("127.0.0.1", "::1", "localhost"):
                return 403, {"error": "loopback_only"}
            tid = str(body.get("turn_id") or "").strip()
            if not tid:
                return 400, {"error": "missing_turn_id"}
            try:
                if path == "/v1/openai/turn/checkpoint":
                    res = self._turn_tm.checkpoint_turn(
                        tid,
                        str(body.get("root") or "."),
                        list(body.get("rel_paths") or []),
                        meta=body.get("meta") if isinstance(body.get("meta"), dict) else None,
                    )
                    with self._openai_conduit_lock:
                        if tid in self._turn_ledger:
                            self._turn_ledger[tid]["checkpointed"] = True
                    return 200, res
                if path == "/v1/openai/turn/finalize":
                    res = self._turn_tm.finalize_turn(tid)
                    return (200 if res.get("ok") else 404), res
                res = self._turn_tm.rollback_turn(tid, force=bool(body.get("force", False)))
                if res.get("ok"):
                    with self._openai_conduit_lock:
                        if tid in self._turn_ledger:
                            self._turn_ledger[tid]["rolled_back"] = True
                    try:
                        self.pulse.publish("llm.turn_rollback", res, app="hydra-conduit", relay=False)
                    except Exception:
                        pass
                return (200 if res.get("ok") else 409), res
            except ValueError as exc:
                return 400, {"error": str(exc)}

        if path in ("/v1/spore/distill", "/v1/spore/pack", "/v1/spore/hatch", "/v1/spore/engram", "/v1/spore/screen", "/v1/spore/watch"):
            if path != "/v1/spore/screen" and client_ip not in ("127.0.0.1", "::1", "localhost"):
                return 403, {"error": "loopback_only"}
            try:
                if path == "/v1/spore/watch":
                    w_act = str(body.get("action") or "status").lower()
                    if w_act in ("tick", "sync", "sync_now"):
                        coroner_cb = None
                        if bool(body.get("run_coroner", True)) and self._agent_bus is not None and hasattr(self._agent_bus, "symbiont"):
                            coroner_cb = self._scan_coroner
                        return 200, self._spore_watcher.tick_if_due(
                            force=bool(body.get("force", True)),
                            coroner_fn=coroner_cb,
                            node_name=str(self.daemon.config.node_name),
                            pulse_fn=lambda topic, payload: self.pulse.publish(topic, payload, app="spore-watcher", relay=False),
                        )
                    if w_act == "add_source":
                        res_a = self._spore_watcher.add_source(str(body.get("path") or ""), kind=str(body.get("kind") or "lesson"))
                        return (200 if res_a.get("ok") else 400), res_a
                    if w_act == "remove_source":
                        return 200, self._spore_watcher.remove_source(str(body.get("path") or ""))
                    if w_act in ("enable", "disable", "configure"):
                        return 200, self._spore_watcher.configure(
                            enabled=(True if w_act == "enable" else (False if w_act == "disable" else (body.get("enabled") if "enabled" in body else None))),
                            interval_s=(float(body["interval_s"]) if body.get("interval_s") is not None else None),
                            auto_pack=(bool(body["auto_pack"]) if "auto_pack" in body else None),
                            auto_coroner=(bool(body["auto_coroner"]) if "auto_coroner" in body else None),
                        )
                    return 200, self._spore_watcher.status()
                if path == "/v1/spore/screen":
                    qg = QuarantineGuard.from_policy_file(body["policy_file"]) if body.get("policy_file") else self._spore.quarantine
                    return 200, qg.screen_text(str(body.get("text") or ""), source_path=str(body.get("source_path") or ""))
                if path == "/v1/spore/distill":
                    return 200, self._spore.distill_to_local(
                        extra_lessons_paths=list(body.get("lessons") or []),
                        policy_file=(str(body["policy_file"]) if body.get("policy_file") else None),
                    )
                if path == "/v1/spore/pack":
                    sp = Path(str(body["path"])) if body.get("path") else (self._spore.chimera_dir / "chimera.spore")
                    return 200, self._spore.pack(
                        sp,
                        extra_lessons_paths=list(body.get("lessons") or []),
                        policy_file=(str(body["policy_file"]) if body.get("policy_file") else None),
                        passphrase=str(body.get("passphrase") or ""),
                        node_name=str(self.daemon.config.node_name),
                    )
                if path == "/v1/spore/hatch":
                    sp = Path(str(body["path"])) if body.get("path") else (self._spore.chimera_dir / "chimera.spore")
                    res = self._spore.hatch(
                        sp,
                        target_chimera_dir=(Path(str(body["target_dir"])) if body.get("target_dir") else None),
                        passphrase=str(body.get("passphrase") or ""),
                        dry_run=bool(body.get("dry_run", False)),
                    )
                    if res.get("ok") and not body.get("dry_run") and not body.get("target_dir"):
                        self._dna._load()
                    return 200, res
                return 200, self._spore.record_engram(
                    str(body.get("title") or "engram"),
                    str(body.get("body") or body.get("text") or ""),
                    kind=str(body.get("kind") or "lesson"),
                    tags=list(body.get("tags") or []),
                    proof_receipt=(body.get("proof_receipt") if isinstance(body.get("proof_receipt"), dict) else None),
                )
            except (ValueError, PermissionError, OSError) as exc:
                return 400, {"error": str(exc)}

        if path in ("/v1/dna/scan", "/v1/dna/classify", "/v1/dna/sanitize", "/v1/dna/durability"):
            from .ct_scanner import audit_instruction_durability, classify_response, ct_scan, sanitize_prompt

            if path == "/v1/dna/classify":
                return 200, classify_response(str(body.get("text") or ""), marker=str(body.get("marker") or ""))
            if path == "/v1/dna/sanitize":
                return 200, sanitize_prompt(str(body.get("text") or ""))
            if path == "/v1/dna/durability":
                return 200, audit_instruction_durability(
                    str(body.get("path") or ""),
                    measured_lift=(float(body["measured_lift"]) if body.get("measured_lift") is not None else None),
                    pinned_sha256=str(body.get("pinned_sha256") or ""),
                )
            if client_ip not in ("127.0.0.1", "::1", "localhost"):
                return 403, {"error": "loopback_only"}
            base_u = str(body.get("base_url") or "").strip()
            mdl = str(body.get("model") or "").strip()
            if not base_u or not mdl:
                return 400, {"error": "missing_base_url_or_model"}
            dna = ct_scan(
                base_u,
                mdl,
                api_key=str(body.get("api_key") or ""),
                protocol=str(body.get("protocol") or "openai"),
                mode=str(body.get("mode") or "quick"),
                timeout_s=float(body.get("timeout_s") or 25.0),
            )
            return 200, self._dna.upsert(dna)

        if path in ("/v1/secrets/set", "/v1/secrets/get"):
            if client_ip not in ("127.0.0.1", "::1", "localhost"):
                return 403, {"error": "loopback_only"}
            tok = headers.get("X-Chimera-Token") or body.get("token")
            if not self.secrets.authorize(tok):
                return 401, {"error": "invalid_boot_token"}
            if path == "/v1/secrets/set":
                try:
                    return 200, self.secrets.set_secret(
                        name=str(body.get("name") or ""),
                        value=str(body.get("value") or ""),
                        allowed_apps=body.get("allowed_apps"),
                    )
                except ValueError as exc:
                    return 400, {"error": str(exc)}
            res = self.secrets.get_secret(
                name=str(body.get("name") or ""),
                app=str(body.get("app") or headers.get("X-Chimera-App") or ""),
            )
            return (200 if res.get("ok") else 403), res

        if path == "/v1/cartridges":
            try:
                return 200, self.set_cartridge(str(body.get("name") or ""), bool(body.get("enabled", True)))
            except ValueError as exc:
                return 400, {"error": str(exc)}

        if path == "/v1/cartridges/enable-all":
            return 200, self.enable_all_cartridges()

        if path == "/v1/vgpu/route":
            if not self._cartridge_enabled.get("vgpu_pareto", True):
                return 503, {"error": "cartridge_disabled:vgpu_pareto"}
            return 200, self.vgpu.pareto_route(
                max_ms=float(body.get("max_ms") or 500.0),
                max_cost_usd=float(body.get("max_cost_usd") or 0.0),
                min_tier=str(body.get("min_tier") or "standard"),
                payload_bytes=int(body.get("payload_bytes") or 1024),
            )

        if path in ("/v1/vgpu/embed", "/v1/openai/v1/embeddings"):
            if not self._cartridge_enabled.get("vgpu_pareto", True):
                return 503, {"error": "cartridge_disabled:vgpu_pareto"}
            inp = body.get("input", body.get("texts", ""))
            return 200, self.vgpu.embed_openai_compat(
                inputs=inp,
                model=str(body.get("model") or "chimera-vsa-embed-256"),
                dim=int(body.get("dimensions") or body.get("dim") or 256),
                app=str(body.get("app") or headers.get("X-Chimera-App") or "external"),
                allow_peer_offload=bool(body.get("allow_peer_offload", True)),
                prefer_cuda=bool(body.get("prefer_cuda", False)),
            )

        if path in ("/v1/openai/v1/chat/completions", "/v1/openai/v1/responses", "/v1/openai/v1/completions"):
            sub_ep = path[len("/v1/openai") :]
            model_name = str(body.get("model") or "")
            gateways = self._discover_openai_gateways(headers, model=model_name)
            candidates: list[tuple[str, dict[str, str]]] = [
                (f"{base}{sub_ep}", extra) for base, extra in gateways
            ]
            import urllib.error as _ue
            import urllib.request as _ur

            opener = direct_opener()
            base_hdrs = {"Content-Type": "application/json"}
            if headers.get("Authorization"):
                base_hdrs["Authorization"] = str(headers.get("Authorization"))
            last_err = ""
            for target_url, extra_hdrs in candidates:
                try:
                    hdrs = {**base_hdrs, **extra_hdrs}
                    req = _ur.Request(target_url, data=raw_body, headers=hdrs, method="POST")
                    with opener.open(req, timeout=60.0) as r:
                        data = json.loads(r.read().decode("utf-8"))
                    if isinstance(data, dict):
                        data.setdefault("chimera_relay_via", target_url)
                    return r.status, data if isinstance(data, dict) else {"data": data}
                except _ue.HTTPError as e:
                    try:
                        return e.code, json.loads(e.read().decode("utf-8"))
                    except Exception:
                        return e.code, {"error": str(e)}
                except Exception as exc:
                    last_err = str(exc)
            return 503, {"error": f"openai_relay_unavailable:{last_err}", "hint": "Ensure a local OpenAI gateway is linked (needs=['openai']) or tquota (:12500) is active."}

        if path == "/v1/vgpu/compute":
            if not self._cartridge_enabled.get("vgpu_pareto", True):
                return 503, {"error": "cartridge_disabled:vgpu_pareto"}
            try:
                return 200, self.vgpu.compute_unified(
                    task_kind=str(body.get("task_kind") or "embed"),
                    payload=body.get("payload") or {},
                    prefer_cuda=bool(body.get("prefer_cuda", False)),
                    profile=body.get("profile") or None,
                    app=str(body.get("app") or headers.get("X-Chimera-App") or "external"),
                )
            except ValueError as exc:
                return 400, {"error": str(exc)}
            except Exception as exc:
                return 502, {"error": str(exc)}

        if path == "/v1/jobs/create":
            if not self._cartridge_enabled.get("immortal_jobs", True):
                return 503, {"error": "cartridge_disabled:immortal_jobs"}
            return 200, self.jobs.create_job(
                job_id=body.get("job_id"),
                app=str(body.get("app") or headers.get("X-Chimera-App") or "system"),
                name=str(body.get("name") or "workflow"),
                total_steps=int(body.get("total_steps") or 1),
                meta=body.get("meta") or {},
            )

        if path == "/v1/jobs/step":
            if not self._cartridge_enabled.get("immortal_jobs", True):
                return 503, {"error": "cartridge_disabled:immortal_jobs"}
            try:
                return 200, self.jobs.checkpoint_step(
                    job_id=str(body.get("job_id") or ""),
                    step_key=str(body.get("step_key") or ""),
                    step_index=int(body.get("step_index") or 0),
                    status=str(body.get("status") or "completed"),
                    result=body.get("result"),
                )
            except ValueError as exc:
                return 400, {"error": str(exc)}

        if path == "/v1/browser/session":
            if not self._cartridge_enabled.get("browser_grid", True):
                return 503, {"error": "cartridge_disabled:browser_grid"}
            try:
                result = self.browser.acquire_session(
                    app=str(body.get("app") or headers.get("X-Chimera-App") or "external"),
                    zero_media=bool(body.get("zero_media", True)),
                    ttl_s=float(body.get("ttl_s") or 120.0),
                )
                status = 200
            except Exception as exc:
                status, result = 503, {"error": str(exc)}
            try:
                self._observe_activity("browser.session", status == 200, status)
            except OSError:
                pass
            return status, result

        if path == "/v1/browser/close":
            return 200, self.browser.release_session(
                session_id=str(body.get("session_id") or ""),
                shutdown_if_empty=bool(body.get("shutdown_if_empty", False)),
            )

        if path == "/v1/zygote/exec":
            if not self._cartridge_enabled.get("zygote_canary", True):
                return 503, {"error": "cartridge_disabled:zygote_canary"}
            try:
                return 200, self.zygote.execute(
                    kernel=str(body.get("kernel") or ""),
                    payload=body.get("payload") or {},
                    prefer_fork=bool(body.get("prefer_fork", True)),
                )
            except Exception as exc:
                return 400, {"error": str(exc)}

        if path == "/v1/canary/compare":
            if not self._cartridge_enabled.get("zygote_canary", True):
                return 503, {"error": "cartridge_disabled:zygote_canary"}
            b_url = str(body.get("baseline_url") or "")
            c_url = str(body.get("canary_url") or "")
            if not b_url or not c_url:
                return 400, {"error": "baseline_url_and_canary_url_required"}
            return 200, self.canary.compare(
                baseline_url=b_url,
                canary_url=c_url,
                paths=body.get("paths"),
                samples=int(body.get("samples") or 5),
                max_p95_regression_ratio=float(body.get("max_p95_regression_ratio") or 1.5),
                ignore_keys=body.get("ignore_keys"),
            )

        if path == "/v1/vault-sql/register":
            try:
                return 200, self.vault_sql.register_db(
                    name=str(body.get("name") or ""),
                    path=str(body.get("path") or ""),
                    role=str(body.get("role") or "primary"),
                )
            except Exception as exc:
                return 400, {"error": str(exc)}

        if path == "/v1/vault-sql/sync":
            try:
                if body.get("snapshot"):
                    return 200, self.vault_sql.install_replica_snapshot(str(body.get("name") or ""), body["snapshot"])
                return 200, self.vault_sql.sync_from_peer(
                    name=str(body.get("name") or ""),
                    peer_base=body.get("peer_base"),
                )
            except Exception as exc:
                return 502, {"error": str(exc)}

        if path == "/v1/vault-sql/query":
            try:
                return 200, self.vault_sql.query_readonly(
                    name=str(body.get("name") or ""),
                    sql=str(body.get("sql") or ""),
                    params=body.get("params"),
                    limit=int(body.get("limit") or 200),
                )
            except ValueError as exc:
                return 400, {"error": str(exc)}
            except Exception as exc:
                return 404, {"error": str(exc)}

        if path == "/v1/vgpu/workers/register":
            try:
                return 200, self.vgpu.register_remote_worker(body)
            except Exception as exc:
                return 400, {"error": str(exc)}

        if path == "/v1/vgpu/colab/exec":
            if not self._cartridge_enabled.get("vgpu_pareto", True):
                return 503, {"error": "cartridge_disabled:vgpu_pareto"}
            try:
                return 200, self.colab.exec_task(
                    task_kind=str(body.get("task_kind") or "cuda_embed"),
                    payload=body.get("payload") or {},
                    profile=body.get("profile") or None,
                    session_name=body.get("session") or None,
                    keep_session=bool(body.get("keep_session", False)),
                    require_gpu=bool(body.get("require_gpu", False)),
                    allow_heavy_gpu=bool(body.get("allow_heavy_gpu", False)),
                )
            except Exception as exc:
                return 502, {"error": str(exc)}

        if path == "/v1/vgpu/colab/stop":
            sess = str(body.get("session") or "").strip()
            if not sess:
                return 400, {"error": "missing_session"}
            return 200, self.colab.stop_session(sess)

        if path == "/v1/vgpu/colab/tunnel-cmd":
            sess = str(body.get("session") or "chimera_t4").strip()
            lport = int(body.get("local_port") or 9795)
            rport = int(body.get("remote_port") or 9795)
            cmd = self.colab.build_ssh_tunnel_command(sess, local_port=lport, remote_port=rport)
            return 200, {"ok": True, "session": sess, "local_port": lport, "remote_port": rport, "cmd": cmd}

        if path == "/v1/vgpu/colab/auto-exec":
            if not self._cartridge_enabled.get("vgpu_pareto", True):
                return 503, {"error": "cartridge_disabled:vgpu_pareto"}
            try:
                return 200, self.colab.auto_execute(
                    task_kind=str(body.get("task_kind") or "cuda_embed"),
                    payload=body.get("payload") or {},
                    profile=body.get("profile") or None,
                    require_gpu=bool(body.get("require_gpu", True)),
                    allow_heavy_gpu=bool(body.get("allow_heavy_gpu", False)),
                )
            except Exception as exc:
                return 502, {"error": str(exc)}

        if path == "/v1/vgpu/colab/policy":
            try:
                pol = self.colab.update_policy(body)
                return 200, {"ok": True, "policy": pol, "autonomous": self.colab.autonomous_state()}
            except ValueError as exc:
                return 400, {"error": str(exc)}

        if path == "/v1/vgpu/ptx-bench":
            return 200, self.vgpu.run_ptx_benchmark(
                int(body.get("n") or 16384), force=bool(body.get("force", False))
            )

        if path == "/v1/rlnc/folded-bench":
            return 200, CristaeFoldedCavityRLNC.run_benchmark(
                payload_bytes=max(1024, min(65536, int(body.get("payload_bytes") or 16384))),
                loss_rate=max(0.05, min(0.45, float(body.get("loss_rate") or 0.32))),
            )

        if path == "/v1/ghost/run":
            if not self._cartridge_enabled.get("ghost_bubble", True):
                return 503, {"error": "cartridge_disabled:ghost_bubble"}
            try:
                return 200, self.ghost.run_bubble(
                    target_dir=str(body.get("target_dir") or ""),
                    cmd=body.get("cmd") or "",
                    timeout_s=float(body.get("timeout_s") or 30.0),
                    auto_discard=bool(body.get("auto_discard", False)),
                )
            except Exception as exc:
                return 400, {"error": str(exc)}

        if path == "/v1/ghost/commit":
            try:
                return 200, self.ghost.commit(str(body.get("bubble_id") or ""))
            except Exception as exc:
                return 404, {"error": str(exc)}

        if path == "/v1/ghost/discard":
            return 200, self.ghost.discard(str(body.get("bubble_id") or ""))

        # --- v19 CHIMERA-HYPERDESK POST routes ---
        if path.startswith("/v1/hyperdesk/"):
            if not self._cartridge_enabled.get("hyper_desk", True):
                return 503, {"error": "cartridge_disabled:hyper_desk"}
            if path == "/v1/hyperdesk/optimize":
                return 200, self.hyper_desk.optimize_now(
                    reap_orphans=bool(body.get("reap_orphans", True)),
                    apply_cryo=bool(body.get("apply_cryo", True)),
                    apply_silicon_wall=bool(body.get("apply_silicon_wall", True)),
                    apply_sync_dam=bool(body.get("apply_sync_dam", True)),
                    apply_hydra=bool(body.get("apply_hydra", True)),
                    dry_run=bool(body.get("dry_run", False)),
                )
            if path == "/v1/hyperdesk/soft-shield":
                if str(body.get("action") or "apply").strip().lower() == "restore":
                    return 200, self.hyper_desk.restore_soft_batch_shield()
                return 200, self.hyper_desk.apply_soft_batch_shield(
                    promote_vips=bool(body.get("promote_vips", True)),
                    demote_batch=bool(body.get("demote_batch", True)),
                    extra_batch_pids=(list(body["extra_batch_pids"]) if isinstance(body.get("extra_batch_pids"), list) else None),
                    dry_run=bool(body.get("dry_run", False)),
                )
            if path == "/v1/hyperdesk/cryo":
                return 200, self.hyper_desk.apply_cryo(
                    min_ws_mb=float(body.get("min_ws_mb") or 40.0),
                    allow_suspend=bool(body.get("allow_suspend", False)),
                    dry_run=bool(body.get("dry_run", False)),
                )
            if path == "/v1/hyperdesk/thaw":
                return 200, self.hyper_desk.thaw_all()
            if path == "/v1/hyperdesk/silicon-wall":
                return 200, self.hyper_desk.apply_silicon_wall(
                    release_to_full=bool(body.get("release_to_full", False)),
                    dry_run=bool(body.get("dry_run", False)),
                )
            if path == "/v1/hyperdesk/reap-orphans":
                return 200, self.hyper_desk.reap_orphans(dry_run=bool(body.get("dry_run", True)))
            if path == "/v1/hyperdesk/hydra":
                return 200, self.hyper_desk.collapse_hydra(dry_run=bool(body.get("dry_run", False)))
            if path == "/v1/hyperdesk/sync-dam":
                return 200, self.hyper_desk.apply_sync_dam(
                    suspend=bool(body.get("suspend", False)),
                    release=bool(body.get("release", False)),
                    dry_run=bool(body.get("dry_run", False)),
                )
            if path == "/v1/hyperdesk/vram/bench":
                return 200, self.hyper_desk.vram_swap.benchmark(payload_mb=float(body.get("payload_mb") or 4.0))
            if path == "/v1/hyperdesk/vram/yield":
                return 200, self.hyper_desk.vram_swap.yield_vram(drop_pages=bool(body.get("drop_pages", False)))
            if path == "/v1/hyperdesk/cortex/watch":
                try:
                    return 200, self.hyper_desk.cortex_watch_scan(str(body.get("dir") or "."))
                except Exception as exc:
                    return 400, {"error": str(exc)}
            if path == "/v1/hyperdesk/autonomic":
                action = str(body.get("action") or "").strip().lower()
                if action == "on":
                    return 200, self.hyper_desk.start_autonomic()
                if action == "off":
                    return 200, self.hyper_desk.stop_autonomic(restore_defaults=bool(body.get("restore_defaults", True)))
                if action == "tick":
                    return 200, self.hyper_desk.autonomic_tick_once(
                        force_patrol=bool(body.get("force_patrol", True)),
                        force_orphan=bool(body.get("force_orphan", False)),
                        dry_run=bool(body.get("dry_run", False)),
                    )
                if isinstance(body.get("policy"), dict):
                    try:
                        return 200, self.hyper_desk.update_autonomic_policy(body["policy"])
                    except ValueError as exc:
                        return 400, {"ok": False, "error": str(exc)}
                return 200, self.hyper_desk.get_autonomic_status()
            if path == "/v1/hyperdesk/mirage/promote":
                return 200, self.hyper_desk.mirage.promote(
                    str(body.get("path") or ""),
                    max_repo_gb=float(body.get("max_repo_gb") or 8.0),
                    dry_run=bool(body.get("dry_run", False)),
                )
            if path == "/v1/hyperdesk/mirage/demote":
                return 200, self.hyper_desk.mirage.demote(str(body.get("path") or ""))
            if path == "/v1/hyperdesk/mirage/sync":
                p = body.get("path")
                return 200, self.hyper_desk.mirage.sync_back(str(p) if p else None)
            if path == "/v1/hyperdesk/mirage/bench":
                return 200, self.hyper_desk.mirage.benchmark_dir(
                    str(body.get("path") or "."),
                    max_files=int(body.get("max_files") or 200),
                )
            if path == "/v1/hyperdesk/stasis/hibernate":
                return 200, self.hyper_desk.stasis_hibernate(
                    min_ws_mb=float(body.get("min_ws_mb") or 20.0),
                    dry_run=bool(body.get("dry_run", False)),
                )
            if path == "/v1/hyperdesk/stasis/wake":
                app_nm = str(body.get("app") or "")
                if app_nm:
                    return 200, self.hyper_desk.stasis.wake_family(app_name=app_nm)
                return 200, self.hyper_desk.stasis.wake_all()
            if path == "/v1/hyperdesk/gpu-phoenix":
                return 200, self.hyper_desk.gpu_phoenix(
                    threshold_commit_mb=float(body.get("threshold_commit_mb") or 1600.0),
                    allow_recycle=bool(body.get("allow_recycle", False)),
                )
            if path == "/v1/hyperdesk/gpu-fence":
                return 200, self.hyper_desk.gpu_fence.apply_fence(
                    overwrite_existing=bool(body.get("overwrite_existing", False)),
                    dry_run=bool(body.get("dry_run", False)),
                )
            if path == "/v1/hyperdesk/thermostat":
                mode = str(body.get("mode") or "").strip().lower()
                if mode:
                    if self.hyper_desk.aether_active and mode != "turbo_100":
                        return 409, {"ok": False, "error": "Aether leaves CPU scheduling and boost to Windows"}
                    try:
                        res = self.hyper_desk.thermostat.set_mode(mode)
                        self.hyper_desk.update_autonomic_policy({"thermostat_mode": mode})
                        return 200, res
                    except ValueError as exc:
                        return 400, {"error": str(exc)}
                return 200, self.hyper_desk.thermostat.status()

        if path == "/v1/exile/run":
            if client_ip not in ("127.0.0.1", "::1", "localhost"):
                return 403, {"error": "submit_exile_through_local_anchor"}
            if not self._cartridge_enabled.get("hyper_desk", True):
                return 503, {"error": "cartridge_disabled:hyper_desk"}
            duration = body.get("timeout_s", 120)
            if type(duration) not in (int, float) or not 1 <= duration <= 300:
                return 400, {"error": "invalid_build_timeout"}
            return 200, self.hyper_desk.exile.run(
                str(body.get("cmd") or ""),
                cwd=body.get("cwd") or None,
                target=str(body.get("target") or "auto"),
                sync_workspace=bool(body.get("sync_workspace", False)),
                timeout_s=duration,
                environment_id=body.get("environment_id", ""),
                reuse=body.get("reuse") is True,
                artifacts=body.get("artifacts", []),
                require_io_limit=body.get("require_io_limit") is True,
            )

        if path == "/v1/exile/handoff":
            if not self._cartridge_enabled.get("immortal_jobs", True):
                return 503, {"error": "cartridge_disabled:immortal_jobs"}
            pref = body.get("prefer_target")
            if isinstance(pref, str) and pref.strip().lower() in ("", "auto"):
                pref = None

            def _decode_block(value: Any) -> bytes:
                if not isinstance(value, dict):
                    return value if isinstance(value, bytes) else str(value).encode("utf-8")
                encoded = value.get("b64", value.get("base64"))
                if (not isinstance(encoded, str) or
                        ("base64" in value and value["base64"] != encoded)):
                    raise ValueError("a binary block requires one unambiguous base64 string")
                # Keep accepting wrapped base64 while rejecting mistyped or damaged data.
                return base64.b64decode(b"".join(encoded.encode("ascii").split()), validate=True)

            def _decode_blocks(raw_blocks: Any) -> dict[str, bytes] | list[bytes] | None:
                if raw_blocks is None:
                    return None
                if isinstance(raw_blocks, dict):
                    return {str(k): _decode_block(v) for k, v in raw_blocks.items()}
                if isinstance(raw_blocks, list):
                    return [_decode_block(v) for v in raw_blocks]
                raise ValueError("blocks must be an object or list")

            try:
                raw_steps = body.get("steps")
                if raw_steps is None:
                    steps = [{
                        "step_key": str(body.get("step_key") or "step_0"),
                        "step_index": int(body.get("step_index") or 0),
                        "payload": body.get("payload"),
                        "blocks": _decode_blocks(body.get("blocks")),
                        "op": str(body.get("op") or "sha256_manifest"),
                        "params": body.get("params") if isinstance(body.get("params"), dict) else {},
                        "block_size": int(body.get("block_size") or 4096),
                        "prefer_target": pref,
                    }]
                else:
                    if not isinstance(raw_steps, list) or not raw_steps:
                        return 400, {"ok": False, "error": "steps_must_be_non_empty_list"}
                    steps = []
                    for idx, sp in enumerate(raw_steps):
                        if not isinstance(sp, dict):
                            return 400, {"ok": False, "error": f"step_{idx}_must_be_object"}
                        sp_copy = dict(sp)
                        if "blocks" in sp_copy:
                            sp_copy["blocks"] = _decode_blocks(sp_copy.get("blocks"))
                        steps.append(sp_copy)
                res = self.exile_handoff.handoff_job(
                    steps,
                    job_id=body.get("job_id") or None,
                    app=str(body.get("app") or headers.get("X-Chimera-App") or "exile"),
                    name=str(body.get("name") or "exile_handoff"),
                    meta=body.get("meta") if isinstance(body.get("meta"), dict) else None,
                    max_retries=int(body["max_retries"]) if body.get("max_retries") is not None else None,
                    prefer_target=pref,
                )
                queued = res.get("queue") or {}
                if res.get("state") in ("deferred", "indeterminate") and queued.get("stored") and queued.get("id"):
                    return 202, res
                return (200 if res.get("ok") else 502), res
            except (ValueError, KeyError, TypeError) as exc:
                return 400, {"ok": False, "error": str(exc)}
            except Exception as exc:
                return 502, {"ok": False, "error": str(exc)}

        if path == "/v1/evidence/record":
            if client_ip not in ("127.0.0.1", "::1", "localhost"):
                return 403, {"error": "loopback_only"}
            cap = str(body.get("capability") or "").strip()
            if not cap:
                return 400, {"ok": False, "error": "capability_required"}
            try:
                entry = self.evidence.record(
                    cap,
                    execution_node=str(body.get("execution_node") or self.daemon.config.node_name),
                    fallback_mode=body.get("fallback_mode"),
                    ttl_s=float(body.get("ttl_s") if body.get("ttl_s") is not None else 300.0),
                    verified=bool(body.get("verified", True)),
                    violated=bool(body.get("violated", False)),
                    metrics=body.get("metrics") if isinstance(body.get("metrics"), dict) else None,
                    receipt_id=body.get("receipt_id"),
                )
                en = True if cap == "connect" else bool(self._cartridge_enabled.get(cap, True))
                return 200, {
                    "ok": True,
                    "entry": entry,
                    "evaluated": self.evidence.evaluate(cap, enabled=en),
                }
            except (TypeError, ValueError) as exc:
                return 400, {"ok": False, "error": str(exc)}

        # --- CHIMERA-ONE Organ 3: Zero-Spawn Agent Hyper-Bus POST routes (loopback only) ---
        if path.startswith("/v1/agent/"):
            if client_ip not in ("127.0.0.1", "::1", "localhost"):
                return 403, {"ok": False, "error": "loopback_only"}
            if path == "/v1/agent/xray-batch":
                ops = body.get("ops")
                if not isinstance(ops, list) or not ops:
                    return 400, {"ok": False, "error": "ops_must_be_non_empty_list"}
                res = self.agent_bus.xray_batch(
                    ops,
                    cwd=body.get("cwd") or None,
                    max_workers=int(body.get("max_workers") or 8),
                    compact=bool(body.get("compact", True)),
                    agent_id=str(body.get("agent_id") or ""),
                )
                self._observe_activity("agent.xray_batch", res["ok"], res["ops_count"])
                try:
                    self.daemon.record_flow(
                        "compute",
                        "agent",
                        "akashic-bus",
                        "XRAY_BATCH",
                        detail=f"ops={res.get('ops_count', 0)} ok={res.get('ok_count', 0)} ps=0",
                        ms=float(res.get("elapsed_ms") or 0.0),
                        ok=bool(res.get("ok")),
                    )
                except Exception:
                    pass
                return 200, res
            if path == "/v1/agent/callgraph-slice":
                repo = str(body.get("repo") or ".").strip()
                symbol = str(body.get("symbol") or "").strip()
                if not symbol:
                    return 400, {"ok": False, "error": "symbol_required"}
                res = self.agent_bus.callgraph_slice(
                    repo,
                    symbol,
                    depth=int(body.get("depth") if body.get("depth") is not None else 2),
                    include_tests=bool(body.get("include_tests", True)),
                    max_chars=int(body.get("max_chars") or 4500),
                )
                try:
                    self.daemon.record_flow(
                        "compute",
                        "agent",
                        "callgraph",
                        "CALLGRAPH_SLICE",
                        detail=f"sym={symbol[:28]} chars={res.get('chars_used', 0)}",
                        ms=float(res.get("elapsed_ms") or 0.0),
                        ok=bool(res.get("ok")),
                    )
                except Exception:
                    pass
                return (200 if res.get("ok") else 404), res
            if path == "/v1/agent/commit-verify":
                repo = str(body.get("repo") or ".").strip()
                res = self.agent_bus.commit_verify(
                    repo,
                    files=(list(body["files"]) if isinstance(body.get("files"), list) else None),
                    run_tests=bool(body.get("run_tests", True)),
                    explicit_tests=(list(body["explicit_tests"]) if isinstance(body.get("explicit_tests"), list) else None),
                    max_tests=int(body.get("max_tests") or 4),
                    timeout_s=float(body.get("timeout_s") or 60.0),
                    use_cache=bool(body.get("use_cache", True)),
                    compact=bool(body.get("compact", True)),
                )
                try:
                    self.daemon.record_flow(
                        "compute",
                        "agent",
                        "verify",
                        "COMMIT_VERIFY",
                        detail=f"files={res.get('files_checked', 0)} hit={res.get('cache_hit', False)}",
                        ms=float(res.get("elapsed_ms") or 0.0),
                        ok=bool(res.get("ok")),
                    )
                except Exception:
                    pass
                return 200, res
            if path == "/v1/agent/hive":
                act = str(body.get("action") or "status").strip().lower()
                hive = self.agent_bus.symbiont.hive
                if act == "lease":
                    return 200, hive.acquire_lease(
                        agent_id=str(body.get("agent_id") or "agent"),
                        repo=str(body.get("repo") or "."),
                        files=(list(body["files"]) if isinstance(body.get("files"), list) else []),
                        intent=str(body.get("intent") or ""),
                        action=str(body.get("lease_action") or "edit"),
                        ttl_s=float(body.get("ttl_s") or 120.0),
                    )
                if act == "release":
                    return 200, hive.release_lease(
                        agent_id=str(body.get("agent_id") or "agent"),
                        repo=(str(body["repo"]) if body.get("repo") else None),
                    )
                if act == "immune_add":
                    return 200, hive.add_immune_rule(
                        pattern=str(body.get("pattern") or ""),
                        warning=str(body.get("warning") or ""),
                        scope=str(body.get("scope") or "global"),
                        severity=str(body.get("severity") or "warn"),
                        created_by=str(body.get("agent_id") or "agent"),
                    )
                if act == "immune_list":
                    return 200, {"ok": True, "rules": hive.list_immune(limit=int(body.get("limit") or 32))}
                if act == "mutate":
                    hive.record_mutation(
                        agent_id=str(body.get("agent_id") or "agent"),
                        repo=str(body.get("repo") or "."),
                        files=(list(body["files"]) if isinstance(body.get("files"), list) else []),
                        kind=str(body.get("kind") or "edit"),
                        detail=str(body.get("detail") or ""),
                    )
                    return 200, {"ok": True}
                return 200, hive.status(repo=(str(body["repo"]) if body.get("repo") else None))
            if path == "/v1/agent/atomic-patch":
                res = self.agent_bus.symbiont.surgeon.atomic_patch(
                    str(body.get("repo") or "."),
                    list(body.get("edits") or []),
                    agent_id=str(body.get("agent_id") or "agent"),
                    run_tests=bool(body.get("run_tests", True)),
                    explicit_tests=(list(body["explicit_tests"]) if isinstance(body.get("explicit_tests"), list) else None),
                    rollback_on_fail=bool(body.get("rollback_on_fail", True)),
                    max_tests=int(body.get("max_tests") or 4),
                    timeout_s=float(body.get("timeout_s") or 60.0),
                    record_immune_on_gate_fail=bool(body.get("record_immune_on_gate_fail", False)),
                )
                try:
                    self.daemon.record_flow(
                        "compute",
                        "agent",
                        "surgeon",
                        "ATOMIC_PATCH",
                        detail=f"committed={res.get('committed')} gate_rej={res.get('gate_rejected')} rb={res.get('rolled_back')}",
                        ms=float(res.get("elapsed_ms") or 0.0),
                        ok=bool(res.get("ok")),
                    )
                except Exception:
                    pass
                return 200, res
            if path == "/v1/agent/precog":
                act = str(body.get("action") or "status").strip().lower()
                precog = self.agent_bus.symbiont.precog
                if act == "notify_save":
                    return 200, precog.notify_save(
                        str(body.get("repo") or "."),
                        list(body.get("files") or body.get("rel_paths") or []),
                        run_shadow_test=bool(body.get("run_shadow_test", True)),
                        explicit_tests=(list(body["explicit_tests"]) if isinstance(body.get("explicit_tests"), list) else None),
                        max_tests=int(body.get("max_tests") or 2),
                        timeout_s=float(body.get("timeout_s") or 25.0),
                        agent_id=str(body.get("agent_id") or "precog"),
                    )
                if act == "watch_start":
                    return 200, precog.start_watch(
                        str(body.get("repo") or "."),
                        run_shadow_test=bool(body.get("run_shadow_test", True)),
                    )
                if act == "watch_stop":
                    return 200, precog.stop_watch(str(body["repo"]) if body.get("repo") else None)
                if act == "prefetch_paths":
                    return 200, precog.prefetch_paths(
                        list(body.get("paths") or []),
                        max_bytes_per_file=int(body.get("max_bytes_per_file") or 65536),
                        warm_cache=bool(body.get("warm_cache", True)),
                    )
                return 200, precog.status()
            if path == "/v1/agent/capsule":
                act = str(body.get("action") or "load").strip().lower()
                caps = self.agent_bus.symbiont.capsules
                if act == "create":
                    return 200, caps.create(
                        str(body.get("repo") or "."),
                        agent_id=str(body.get("agent_id") or "agent"),
                        summary=str(body.get("summary") or ""),
                        focus_files=(list(body["focus_files"]) if isinstance(body.get("focus_files"), list) else None),
                        focus_symbols=(list(body["focus_symbols"]) if isinstance(body.get("focus_symbols"), list) else None),
                        next_steps=(list(body["next_steps"]) if isinstance(body.get("next_steps"), list) else None),
                        include_git=bool(body.get("include_git", True)),
                    )
                if act == "list":
                    return 200, caps.list_capsules(
                        repo=(str(body["repo"]) if body.get("repo") else None),
                        limit=int(body.get("limit") or 10),
                    )
                res_c = caps.load(
                    str(body.get("capsule_id") or "latest"),
                    repo=(str(body["repo"]) if body.get("repo") else None),
                )
                return (200 if res_c.get("ok") else 404), res_c
            if path == "/v1/agent/bootstrap":
                return 200, self.agent_bus.symbiont.bootstrap_snapshot(
                    str(body.get("repo") or "."),
                    agent_id=str(body.get("agent_id") or "agent"),
                )
            if path == "/v1/agent/mirror-race":
                if body.get("offload_peer"):
                    from .peer_guard import guarded_build_required

                    return 409, guarded_build_required()
                res = self.agent_bus.symbiont.mirror_race.race(
                    str(body.get("repo") or "."),
                    list(body.get("candidates") or []),
                    explicit_tests=(list(body["explicit_tests"]) if isinstance(body.get("explicit_tests"), list) else None),
                    commit_winner=bool(body.get("commit_winner", True)),
                    max_tests=int(body.get("max_tests") or 4),
                    timeout_s=float(body.get("timeout_s") or 45.0),
                    agent_id=str(body.get("agent_id") or "agent"),
                    offload_peer=bool(body.get("offload_peer", False)),
                    peer_host=str(body.get("peer_host") or "svhome"),
                    peer_repo=(str(body["peer_repo"]) if body.get("peer_repo") else None),
                    generations=int(body.get("generations") or 1),
                )
                try:
                    self.daemon.record_flow(
                        "compute",
                        "agent",
                        "mirror-race",
                        "MIRROR_RACE",
                        detail=f"winner={res.get('winner_id')} n={res.get('candidates_tested')}",
                        ms=float(res.get("elapsed_ms") or 0.0),
                        ok=bool(res.get("ok")),
                    )
                except Exception:
                    pass
                return 200, res
            if path == "/v1/agent/coroner":
                return 200, self.agent_bus.symbiont.coroner.scan(
                    log_files=(list(body["log_files"]) if isinstance(body.get("log_files"), list) else None),
                    auto_seed_immune=bool(body.get("auto_seed_immune", False)),
                    max_files=int(body.get("max_files") or 6),
                )
            if path == "/v1/agent/exec":
                return 200, self.agent_bus.symbiont.direct_exec.run(
                    list(body.get("argv") or []),
                    cwd=str(body.get("cwd") or "."),
                    stdin_text=body.get("stdin_text"),
                    normalize_lf=bool(body.get("normalize_lf", True)),
                    env_overrides=(dict(body["env_overrides"]) if isinstance(body.get("env_overrides"), dict) else None),
                    timeout_s=float(body.get("timeout_s") or 60.0),
                    max_preview_chars=int(body.get("max_preview_chars") or 2400),
                    pipe_detach_ms=int(body.get("pipe_detach_ms") or 150),
                    query=(str(body["query"]) if body.get("query") else None),
                    find=(str(body["find"]) if body.get("find") else None),
                    hint_kind=(str(body["hint_kind"]) if body.get("hint_kind") else None),
                )
            if path == "/v1/agent/exec-batch":
                raw_jobs = body.get("jobs") if isinstance(body.get("jobs"), list) else body.get("steps")
                res = self.agent_bus.symbiont.exec_batch.run_batch(
                    list(raw_jobs or []),
                    cwd=str(body.get("cwd") or "."),
                    fail_fast=bool(body.get("fail_fast", False)),
                    max_concurrency=int(body.get("max_concurrency") or 4),
                    combined_budget_bytes=int(body.get("digest_budget") or body.get("combined_budget_bytes") or 8800),
                )
                try:
                    self.daemon.record_flow(
                        "compute",
                        "agent",
                        "exec-batch",
                        "EXEC_BATCH",
                        detail=f"jobs={res.get('jobs_total')} ok={res.get('jobs_ok')} saved_b={res.get('bytes_saved')}",
                        ms=float(res.get("elapsed_ms") or 0.0),
                        ok=bool(res.get("ok")),
                    )
                except Exception:
                    pass
                return 200, res
            if path == "/v1/agent/run-dag":
                res = self.agent_bus.symbiont.macro_dag.run_dag(
                    list(body.get("steps") or []),
                    cwd=str(body.get("cwd") or "."),
                    agent_id=str(body.get("agent_id") or "agent"),
                )
                try:
                    self.daemon.record_flow(
                        "compute",
                        "agent",
                        "macro-dag",
                        "MACRO_DAG",
                        detail=f"steps={res.get('steps_run')} ok={res.get('steps_ok')} saved={res.get('llm_turns_collapsed')}",
                        ms=float(res.get("elapsed_ms") or 0.0),
                        ok=bool(res.get("ok")),
                    )
                except Exception:
                    pass
                return 200, res
            if path == "/v1/agent/worktree-epoch":
                act = str(body.get("action") or "epoch_status").strip().lower()
                we = self.agent_bus.symbiont.worktree_epoch
                if act == "create":
                    return 200, we.create_worktree(
                        str(body.get("repo") or "."),
                        agent_id=str(body.get("agent_id") or "agent"),
                        ref=str(body.get("ref") or "HEAD"),
                        name=(str(body["name"]) if body.get("name") else None),
                    )
                if act == "list":
                    return 200, we.list_worktrees(str(body.get("repo") or "."))
                if act == "remove":
                    return 200, we.remove_worktree(
                        str(body.get("repo") or "."),
                        str(body.get("worktree_path") or ""),
                        force=bool(body.get("force", True)),
                    )
                if act == "epoch_claim":
                    return 200, we.epoch_claim(
                        str(body.get("release_dir") or body.get("repo") or "."),
                        agent_id=str(body.get("agent_id") or "agent"),
                        intent=str(body.get("intent") or ""),
                        ttl_s=float(body.get("ttl_s") or 180.0),
                    )
                if act == "epoch_publish":
                    return 200, we.epoch_publish(
                        str(body.get("release_dir") or body.get("repo") or "."),
                        agent_id=str(body.get("agent_id") or "agent"),
                        files=(list(body["files"]) if isinstance(body.get("files"), list) else []),
                        sha256_map=(dict(body["sha256_map"]) if isinstance(body.get("sha256_map"), dict) else None),
                        verified_summary=str(body.get("verified_summary") or ""),
                        daemon_pid=int(body.get("daemon_pid") or 0),
                    )
                return 200, we.epoch_status(
                    str(body["release_dir"]) if body.get("release_dir") else None
                )
            if path == "/v1/agent/release-promote":
                act = str(body.get("action") or "status").strip().lower()
                rp = self.agent_bus.symbiont.release_promote
                if act == "promote":
                    return 200, rp.promote(
                        str(body.get("source_dir") or "."),
                        str(body.get("target_dir") or "."),
                        list(body.get("files") or []),
                        agent_id=str(body.get("agent_id") or "agent"),
                        snapshot_root=(str(body["snapshot_root"]) if body.get("snapshot_root") else None),
                        canary_imports=(list(body["canary_imports"]) if isinstance(body.get("canary_imports"), list) else None),
                        verified_summary=str(body.get("verified_summary") or ""),
                        dry_run=bool(body.get("dry_run", False)),
                    )
                if act == "rollback":
                    return 200, rp.rollback(
                        epoch_id=(str(body["epoch_id"]) if body.get("epoch_id") else None),
                        rollback_dir=(str(body["rollback_dir"]) if body.get("rollback_dir") else None),
                    )
                return 200, rp.status()

        # --- CHIMERA-DARWIN POST routes (lazy-loaded; Law-6 Shadow-only by default) ---
        if path.startswith("/v1/darwin/"):
            darwin = self.agent_bus.symbiont.darwin
            if path == "/v1/darwin/evolve":
                act = str(body.get("action") or "status").strip().lower()
                # Law 3: Protect svhome 2C/4T from heavy neural training loops unless replay/read-only
                if sys.platform.startswith("linux") and act == "neural_evolve" and int(body.get("generations") or 30) > 10:
                    return 409, {"ok": False, "error": "svhome_neural_training_offload_required", "max_svhome_generations": 10}
                res_d = darwin.dispatch(act, **{k: v for k, v in body.items() if k != "action"})
                return (200 if res_d.get("ok") else 400), res_d
            if path == "/v1/darwin/sleep-cycle":
                res_s = darwin.dispatch("sleep_cycle", **body)
                return 200, res_s

        # --- CHIMERA-DYNAMO / AEON POST routes (100% lazy-loaded, 0 B boot RSS) ---
        if path.startswith("/v1/aeon/"):
            aeon = self.agent_bus.symbiont.aeon
            if path == "/v1/aeon/evolve":
                act = str(body.get("action") or "status").strip().lower()
                res_a = aeon.dispatch(act, **{k: v for k, v in body.items() if k != "action"})
                return (200 if res_a.get("ok") else 400), res_a
            if path == "/v1/aeon/speculate":
                res_sp = aeon.dispatch("sptc_speculate", **body)
                return (200 if res_sp.get("ok") else 400), res_sp

        # --- CHIMERA-NOOSPHERE Living Organism POST routes ---
        if path.startswith("/v1/noosphere/"):
            noo = self.agent_bus.symbiont.noosphere
            if path == "/v1/noosphere/dispatch":
                act = str(body.get("action") or "status").strip().lower()
                res_n = noo.dispatch(act, **{k: v for k, v in body.items() if k != "action"})
                return (200 if res_n.get("ok") else 400), res_n
            if path == "/v1/noosphere/tick":
                res_t = noo.dispatch("tick", **body)
                return (200 if res_t.get("ok") else 400), res_t
            if path == "/v1/noosphere/dream":
                res_d = noo.dispatch("dream", **body)
                return (200 if res_d.get("ok") else 400), res_d
            if path == "/v1/noosphere/subconscious":
                res_s = noo.dispatch("subconscious", **body)
                return (200 if res_s.get("ok") else 400), res_s
            if path == "/v1/noosphere/workspace":
                if isinstance(body.get("items"), list):
                    res_w = noo.dispatch("merge_workspace", items=body["items"])
                else:
                    res_w = noo.dispatch("publish_fact", **body)
                return (200 if res_w.get("ok") else 400), res_w
            if path == "/v1/noosphere/sync":
                res_sy = noo.sync_with_peer(
                    peer_base=body.get("peer_base"),
                    timeout=float(body.get("timeout") or 2.5),
                )
                return (200 if res_sy.get("ok") or res_sy.get("skipped") else 502), res_sy
            if path == "/v1/noosphere/sync_exchange":
                res_ex = noo.handle_sync_exchange(body)
                return (200 if res_ex.get("ok") else 400), res_ex
            if path == "/v1/noosphere/deploy-gate":
                res_dg = self.agent_bus.symbiont.eidolon.dispatch("deploy_gate", **body)
                return (200 if res_dg.get("ok") else 400), res_dg

        # --- CHIMERA UNIVERSAL APP-ORGAN HARNESS (CLI-Anything++) POST routes ---
        if path.startswith("/v1/harness/"):
            ah = self.app_harness
            mm = self.mycelium
            is_lb = client_ip in ("127.0.0.1", "::1", "localhost")
            hdr_ci_h = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            tok_h = hdr_ci_h.get("x-chimera-peer-auth") or hdr_ci_h.get("authorization")
            if path == "/v1/harness/remote-exec":
                if not is_lb and not mm.verify_peer_auth(tok_h, is_loopback=False):
                    return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
                res_ah = ah.remote_exec(
                    str(body.get("organ") or ""),
                    str(body.get("action") or body.get("organ_action") or ""),
                    dict(body.get("params") or {}),
                )
                return (200 if res_ah.get("ok") else 400), res_ah
            if not is_lb:
                return 403, {"ok": False, "error": "loopback_only"}
            if path == "/v1/harness/exec":
                res_ah = ah.execute(
                    str(body.get("organ") or ""),
                    str(body.get("action") or body.get("organ_action") or ""),
                    dict(body.get("params") or {}),
                    session_id=str(body.get("session_id") or "default"),
                    allow_remote=bool(body.get("allow_remote", True)),
                )
            elif path == "/v1/harness/undo":
                res_ah = ah.undo(str(body.get("session_id") or "default"))
            elif path == "/v1/harness/redo":
                res_ah = ah.redo(str(body.get("session_id") or "default"))
            elif path == "/v1/harness/race":
                res_ah = ah.dry_run_race(
                    str(body.get("organ") or ""),
                    Path(str(body.get("path") or "")),
                    list(body.get("candidates") or []),
                    commit_winner=bool(body.get("commit_winner", True)),
                    session_id=str(body.get("session_id") or "default"),
                )
            elif path == "/v1/harness/assimilate":
                res_ah = ah.assimilate_diff(
                    str(body.get("name") or "macro"),
                    Path(str(body.get("before_path") or "")),
                    Path(str(body.get("after_path") or "")),
                )
            elif path == "/v1/harness/replay":
                res_ah = ah.replay_macro(
                    str(body.get("name") or ""),
                    list(body.get("target_paths") or []),
                    session_id=str(body.get("session_id") or "default"),
                )
            elif path == "/v1/harness/discover":
                res_ah = ah.discover_organs(index_kioxia=bool(body.get("index_kioxia", True)))
            else:
                return 404, {"ok": False, "error": f"unknown_harness_route:{path}"}
            try:
                self.daemon.record_flow(
                    "compute",
                    mm.node_name,
                    f"organ-{body.get('organ') or 'harness'}",
                    f"HARNESS_{path.rsplit('/', 1)[-1].upper()}",
                    detail=str(res_ah.get("winner") or res_ah.get("executed_on_peer") or res_ah.get("error") or "ok")[:72],
                    ok=bool(res_ah.get("ok")),
                )
            except Exception:
                pass
            return (200 if res_ah.get("ok") else 400), res_ah

        # --- CHIMERA CHRONO-MNEMOSYNE (Mem0++ Zero-LLM Bi-Temporal Graph) POST routes ---
        if path.startswith("/v1/memory/"):
            cg = self.chrono_memory
            mm = self.mycelium
            is_lb = client_ip in ("127.0.0.1", "::1", "localhost")
            hdr_ci_m = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            tok_m = hdr_ci_m.get("x-chimera-peer-auth") or hdr_ci_m.get("authorization")
            if path == "/v1/memory/sync-spore":
                if not is_lb and not mm.verify_peer_auth(tok_m, is_loopback=False):
                    return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
                in_spore = body.get("spore") if isinstance(body.get("spore"), dict) else body
                ing = cg.ingest_spore(in_spore)
                if not ing.get("ok"):
                    return 400, ing
                since_v = float(body.get("since_ts") or 0.0)
                return 200, {
                    "ok": True,
                    "ingested": ing,
                    "reciprocal_spore": cg.export_spore(since_ts=since_v),
                }
            if not is_lb:
                return 403, {"ok": False, "error": "loopback_only"}
            if path == "/v1/memory/remember":
                res_m = cg.remember(
                    str(body.get("content") or ""),
                    repo=str(body.get("repo") or "global"),
                    tier=body.get("tier"),
                    rationale=str(body.get("rationale") or ""),
                    file_path=str(body.get("file_path") or ""),
                    symbol=str(body.get("symbol") or ""),
                    source=str(body.get("source") or "http"),
                    scope_user=str(body.get("scope_user") or body.get("user_id") or "owner"),
                    scope_agent=str(body.get("scope_agent") or body.get("agent_id") or "agent"),
                    scope_session=str(body.get("scope_session") or body.get("session_id") or ""),
                    fact_kind=str(body.get("fact_kind") or ""),
                    polarity=str(body.get("polarity") or ""),
                    subject=str(body.get("subject") or ""),
                    predicate=str(body.get("predicate") or ""),
                    obj=str(body.get("object") or body.get("obj") or ""),
                    edges=list(body.get("edges") or []) if isinstance(body.get("edges"), list) else None,
                    tags=list(body.get("tags") or []) if isinstance(body.get("tags"), list) else None,
                    pinned=body.get("pinned"),
                    supersedes_id=body.get("supersedes_id"),
                    valid_from=body.get("valid_from"),
                    auto_supersede=bool(body.get("auto_supersede", True)),
                    index_kioxia=bool(body.get("index_kioxia", True)),
                )
            elif path == "/v1/memory/recall":
                res_m = cg.recall(
                    str(body.get("query") or body.get("q") or ""),
                    repo=str(body.get("repo") or ""),
                    scope_user=body.get("scope_user") or body.get("user_id"),
                    scope_agent=body.get("scope_agent") or body.get("agent_id"),
                    scope_session=body.get("scope_session") or body.get("session_id"),
                    fact_kind=body.get("fact_kind"),
                    as_of=body.get("as_of"),
                    include_history=bool(body.get("include_history", False)),
                    top_k=int(body.get("top_k") or 8),
                )
            elif path == "/v1/memory/supersede":
                res_m = cg.supersede(
                    str(body.get("old_memory_id") or ""),
                    str(body.get("new_content") or body.get("content") or ""),
                    repo=str(body.get("repo") or "global"),
                    rationale=str(body.get("rationale") or ""),
                    scope_user=str(body.get("scope_user") or body.get("user_id") or "owner"),
                    scope_agent=str(body.get("scope_agent") or body.get("agent_id") or "agent"),
                )
            elif path == "/v1/memory/sync":
                res_m = cg.sync_with_mesh(
                    since_ts=float(body.get("since_ts") or 0.0),
                    timeout_s=float(body.get("timeout_s") or 10.0),
                )
            else:
                return 404, {"ok": False, "error": f"unknown_memory_route:{path}"}
            try:
                self.daemon.record_flow(
                    "sync" if path == "/v1/memory/sync" else "compute",
                    mm.node_name,
                    "chrono-memory",
                    f"MEMORY_{path.rsplit('/', 1)[-1].upper()}",
                    detail=str(res_m.get("memory_id") or len(res_m.get("hits") or []) or res_m.get("error") or "ok")[:72],
                    ok=bool(res_m.get("ok")),
                )
            except Exception:
                pass
            return (200 if res_m.get("ok") else 400), res_m

        # --- CHIMERA HOST-UPGRADE (Strictly Lazy 0-B Boot RSS Unified Control Plane) POST routes ---
        if path.startswith(("/v1/host_upgrade/", "/v1/host-upgrade/")):
            is_lb_hu = client_ip in ("127.0.0.1", "::1", "localhost")
            if not is_lb_hu:
                return 403, {"ok": False, "error": "loopback_only"}
            from .host_upgrade_api import handle_host_upgrade_post

            return handle_host_upgrade_post(self, path, body if isinstance(body, dict) else {})

        # --- CHIMERA KERNEL-EXORCIST (7-Pillar OS Rescue & Multi-Agent Governor) POST routes ---
        if path.startswith("/v1/exorcist/"):
            ke = self.kernel_exorcist
            mm = self.mycelium
            is_lb = client_ip in ("127.0.0.1", "::1", "localhost")
            hdr_ci_e = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            tok_e = hdr_ci_e.get("x-chimera-peer-auth") or hdr_ci_e.get("authorization")
            if path == "/v1/exorcist/exile-run":
                if not is_lb and not mm.verify_peer_auth(tok_e, is_loopback=False):
                    return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
                res_ex = ke.execute_exiled_local(
                    str(body.get("command") or ""),
                    cwd=str(body.get("cwd") or ""),
                    timeout_s=float(body.get("timeout_s") or 60.0),
                )
                return (200 if res_ex.get("ok") else 400), res_ex
            if not is_lb:
                return 403, {"ok": False, "error": "loopback_only"}
            if path == "/v1/exorcist/enforce":
                res_e = ke.enforce_all(
                    dry_run=bool(body.get("dry_run", False)),
                    trim_hydra=bool(body.get("trim_hydra", True)),
                )
            elif path == "/v1/exorcist/release":
                res_e = ke.release_apartheid()
            elif path == "/v1/exorcist/cryo":
                res_e = ke.hydra_cryo_sweep(
                    min_ws_mb=float(body.get("min_ws_mb") or 35.0),
                    max_targets=int(body.get("max_targets") or 64),
                    dry_run=bool(body.get("dry_run", False)),
                )
            elif path == "/v1/exorcist/onedrive-dam":
                res_e = ke.engage_onedrive_dam(
                    trim_ws=bool(body.get("trim_ws", True)),
                    dry_run=bool(body.get("dry_run", False)),
                )
            elif path == "/v1/exorcist/hdd-bypass":
                res_e = ke.bypass_dir_to_flash(
                    str(body.get("path") or ""),
                    dry_run=bool(body.get("dry_run", False)),
                )
            elif path == "/v1/exorcist/hdd-rollback":
                res_e = ke.rollback_junction(str(body.get("path") or ""))
            elif path == "/v1/exorcist/patch-vite":
                res_e = ke.patch_vite_watch_ignored(
                    str(body.get("project_dir") or body.get("path") or ""),
                    dry_run=bool(body.get("dry_run", False)),
                )
            elif path == "/v1/exorcist/admit":
                exile_ok = getattr(mm, "mode", "island") == "federated" and bool(mm.list_peers())
                res_e = ke.admission.admit(
                    str(body.get("command") or ""),
                    agent_id=str(body.get("agent_id") or "agent"),
                    conversation_id=str(body.get("conversation_id") or ""),
                    ttl_s=body.get("ttl_s"),
                    exile_available=exile_ok,
                )
            elif path == "/v1/exorcist/release-lease":
                res_e = ke.admission.release(str(body.get("lease_id") or ""))
            elif path == "/v1/exorcist/exile":
                res_e = ke.exile_run_remote(
                    str(body.get("command") or ""),
                    cwd=str(body.get("cwd") or ""),
                    timeout_s=float(body.get("timeout_s") or 45.0),
                )
            else:
                return 404, {"ok": False, "error": f"unknown_exorcist_route:{path}"}
            try:
                self.daemon.record_flow(
                    "compute",
                    mm.node_name,
                    "kernel-exorcist",
                    f"EXORCIST_{path.rsplit('/', 1)[-1].upper()}",
                    detail=str(res_e.get("exiled_to_peer") or res_e.get("reclaimed_mb") or res_e.get("action") or "ok")[:72],
                    ok=bool(res_e.get("ok")),
                )
            except Exception:
                pass
            return (200 if res_e.get("ok") else 400), res_e

        # --- CHIMERA APEX-SYMBIONT (6-Pillar Autonomous Evolution Engine) POST routes ---
        if path.startswith("/v1/apex/"):
            apx = self.apex_symbiont
            mm = self.mycelium
            is_lb = client_ip in ("127.0.0.1", "::1", "localhost")
            hdr_ci_a = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            tok_a = hdr_ci_a.get("x-chimera-peer-auth") or hdr_ci_a.get("authorization")
            peer_allowed_paths = (
                "/v1/apex/shadow/sync-and-verify",
                "/v1/apex/shadow/race",
                "/v1/apex/phoenix/receive",
                "/v1/apex/antibodies/publish",
            )
            if path in peer_allowed_paths:
                if not is_lb and not mm.verify_peer_auth(tok_a, is_loopback=False):
                    return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
            elif not is_lb:
                return 403, {"ok": False, "error": "loopback_only"}

            if path == "/v1/apex/autopsy":
                res_a = apx.immune.autopsy_pid(
                    int(body.get("pid") or os.getpid()),
                    sample_s=float(body.get("sample_s") or 0.0),
                    emit_antibody=bool(body.get("emit_antibody", False)),
                )
            elif path == "/v1/apex/watch-vaccine":
                res_a = apx.immune.scan_watch_storm_repos(
                    roots=body.get("roots"),
                    file_threshold=int(body.get("file_threshold") or 1000),
                    apply=bool(body.get("apply", False)),
                )
            elif path == "/v1/apex/shadow/sync-and-verify":
                res_a = apx.shadow.sync_and_verify(
                    str(body.get("repo") or "default"),
                    dict(body.get("files") or {}),
                    str(body.get("command") or ""),
                    prefer_remote=bool(body.get("prefer_remote", is_lb)),
                    timeout_s=float(body.get("timeout_s") or 45.0),
                )
            elif path == "/v1/apex/shadow/race":
                res_a = apx.shadow.multiverse_race(
                    str(body.get("repo") or "default"),
                    dict(body.get("base_files") or {}),
                    list(body.get("candidates") or []),
                    str(body.get("verify_cmd") or ""),
                    max_workers=int(body.get("max_workers") or 3),
                    timeout_s=float(body.get("timeout_s") or 30.0),
                    prefer_remote=bool(body.get("prefer_remote", False)),
                )
            elif path == "/v1/apex/phoenix/capture":
                res_a = apx.phoenix.capture_cryo_capsule(str(body.get("name") or "latest"))
            elif path == "/v1/apex/phoenix/resurrect":
                res_a = apx.phoenix.resurrect_capsule(
                    str(body.get("name") or "latest"),
                    dry_run=bool(body.get("dry_run", True)),
                )
            elif path == "/v1/apex/phoenix/boot-hook":
                res_a = apx.phoenix.generate_boot_hook(str(body.get("name") or "latest"))
            elif path == "/v1/apex/phoenix/teleport":
                res_a = apx.phoenix.teleport_capsule(
                    str(body.get("name") or "latest"),
                    peer_name=str(body.get("peer_name") or ""),
                )
            elif path == "/v1/apex/phoenix/receive":
                res_a = apx.phoenix.receive_teleported_capsule(dict(body.get("capsule") or {}))
            elif path == "/v1/apex/organs/record":
                res_a = apx.organs.record_trajectory(
                    str(body.get("session_id") or "default"),
                    list(body.get("steps") or []),
                    label=str(body.get("label") or ""),
                )
            elif path == "/v1/apex/organs/crystallize":
                res_a = apx.organs.crystallize(min_occurrences=int(body.get("min_occurrences") or 2))
            elif path == "/v1/apex/organs/execute":
                res_a = apx.organs.execute_organ(
                    str(body.get("organ_id") or ""),
                    params=body.get("params"),
                    dry_run=bool(body.get("dry_run", True)),
                )
            elif path == "/v1/apex/thermal/hardlink":
                res_a = apx.thermal.hardlink_dedup(
                    str(body.get("src") or ""),
                    str(body.get("dst") or ""),
                    min_bytes=int(body.get("min_bytes") or 4096),
                    max_files=int(body.get("max_files") or 25000),
                    time_budget_s=float(body.get("time_budget_s") or 15.0),
                    dry_run=bool(body.get("dry_run", True)),
                )
            elif path == "/v1/apex/radar/claim":
                res_a = apx.broker.claim_zone(
                    str(body.get("agent_id") or ""),
                    repo=str(body.get("repo") or ""),
                    paths=body.get("paths"),
                    ports=body.get("ports"),
                    pids=body.get("pids"),
                    ttl_s=float(body.get("ttl_s") or 600.0),
                )
            elif path == "/v1/apex/radar/release":
                res_a = apx.broker.release_zone(str(body.get("agent_id") or ""))
            elif path == "/v1/apex/radar/check":
                res_a = apx.broker.check_conflict(
                    str(body.get("agent_id") or ""),
                    repo=str(body.get("repo") or ""),
                    paths=body.get("paths"),
                    ports=body.get("ports"),
                    pids=body.get("pids"),
                )
            elif path == "/v1/apex/antibodies/publish":
                res_a = apx.broker.publish_pain_antibody(
                    str(body.get("symptom") or ""),
                    str(body.get("cause") or ""),
                    str(body.get("fix") or ""),
                    scope=str(body.get("scope") or "global"),
                    agent_id=str(body.get("agent_id") or "agent"),
                )
            elif path == "/v1/apex/broker/route":
                res_a = apx.broker.route_hardware_job(
                    str(body.get("task_kind") or "generic"),
                    requires_os=str(body.get("requires_os") or ""),
                    requires_tool=str(body.get("requires_tool") or ""),
                )
            else:
                return 404, {"ok": False, "error": f"unknown_apex_route:{path}"}
            try:
                self.daemon.record_flow(
                    "compute",
                    mm.node_name,
                    "apex-symbiont",
                    f"APEX_{path.rsplit('/', 1)[-1].upper()}",
                    detail=str(res_a.get("selected_node") or res_a.get("diagnosis") or res_a.get("offloaded_to_peer") or "ok")[:72],
                    ok=bool(res_a.get("ok")),
                )
            except Exception:
                pass
            return (200 if res_a.get("ok") else 400), res_a

        # --- CHIMERA-EIDOLON & MOONSHOT #2-#5 POST routes ---
        if path.startswith("/v1/eidolon/"):
            eid = self.agent_bus.symbiont.eidolon
            if path == "/v1/eidolon/dispatch":
                act = str(body.get("action") or "status").strip().lower()
                res_e = eid.dispatch(act, **{k: v for k, v in body.items() if k != "action"})
                return (200 if res_e.get("ok") else 400), res_e
            if path == "/v1/eidolon/precog-verify":
                res_pv = eid.dispatch("precog_verify", **body)
                return (200 if res_pv.get("ok") else 400), res_pv
            if path == "/v1/eidolon/scout":
                res_sc = eid.dispatch("scout", **body)
                return (200 if res_sc.get("ok") else 400), res_sc
            if path == "/v1/eidolon/fuzz":
                res_fz = eid.dispatch("fuzz", **body)
                return (200 if res_fz.get("ok") else 400), res_fz
            if path == "/v1/eidolon/counterfactual":
                res_cf = eid.dispatch("counterfactual", **body)
                return (200 if res_cf.get("ok") else 400), res_cf
            if path == "/v1/eidolon/autopoiesis":
                res_ap = eid.dispatch("autopoiesis", **body)
                return (200 if res_ap.get("ok") else 400), res_ap
            if path == "/v1/eidolon/synesthesia":
                act_syn = "synesthesia_recall" if body.get("query") else "synesthesia_index"
                res_sy = eid.dispatch(act_syn, **body)
                return (200 if res_sy.get("ok") else 400), res_sy

        # --- CHIMERA-MNEMOSYNE POST routes ---
        if path.startswith("/v1/mnemosyne/") or path in ("/v1/agent/prime", "/v1/agent/shell-guard", "/v1/agent/warm-repl"):
            mn = self.agent_bus.symbiont.mnemosyne
            if path == "/v1/agent/prime":
                res_m = mn.dispatch("prime", **body)
            elif path == "/v1/agent/shell-guard":
                res_m = mn.dispatch("shell_guard", **body)
            elif path == "/v1/agent/warm-repl":
                res_m = mn.dispatch("warm_repl", **body)
            elif path == "/v1/mnemosyne/dispatch":
                act_m = str(body.get("action") or "status").strip().lower()
                res_m = mn.dispatch(act_m, **{k: v for k, v in body.items() if k != "action"})
            elif path == "/v1/mnemosyne/recall":
                res_m = mn.dispatch("raw_recall", **body)
            elif path == "/v1/mnemosyne/ingest":
                res_m = mn.dispatch("raw_ingest", **body)
            elif path == "/v1/mnemosyne/raw-slice":
                res_m = mn.dispatch("raw_slice", **body)
            elif path == "/v1/mnemosyne/doc-page":
                res_m = mn.dispatch("doc_page", **body)
            elif path == "/v1/mnemosyne/arena":
                res_m = mn.dispatch("raw_arena", **body)
            else:
                return 404, {"ok": False, "error": f"unknown_mnemosyne_route:{path}"}
            return (200 if res_m.get("ok") else 400), res_m

        # --- CHIMERA KIOXIA-64G PHYSICAL ORGAN POST routes (dashboard peer_guard + Sovereign Island + 423 Freeze) ---
        if path.startswith("/v1/organ/"):
            hdr_ci_o = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            is_local_o = str(client_ip or "").strip() in ("127.0.0.1", "::1", "localhost", "")
            tok_o = hdr_ci_o.get("x-chimera-peer-auth") or hdr_ci_o.get("authorization")
            if not is_local_o:
                if self.mycelium.mode != "federated":
                    return 403, {"ok": False, "error": f"sovereign_{self.mycelium.mode}_blocked"}
                if tok_o and not self.mycelium.verify_peer_auth(tok_o, is_loopback=False):
                    return 403, {"ok": False, "error": "organ_peer_auth_denied"}
            org = self.kioxia_organ
            if path == "/v1/organ/dispatch":
                act_o = str(body.get("action") or "status").strip().lower()
                res_o = org.dispatch(act_o, **{k: v for k, v in body.items() if k != "action"})
                code_o = 200 if res_o.get("ok") else int(res_o.get("status") or 400)
                return code_o, res_o
            organ_route_map = {
                "/v1/organ/sovereign/unlock": "sovereign_unlock",
                "/v1/organ/sovereign/lock": "sovereign_lock",
                "/v1/organ/sovereign/init": "sovereign_init",
                "/v1/organ/neocortex/flush": "neocortex_flush",
                "/v1/organ/neocortex/recall": "neocortex_recall",
                "/v1/organ/cartridge/build": "cartridge_build",
                "/v1/organ/cartridge/query": "cartridge_query",
                "/v1/organ/gene-bank/record": "gene_record",
                "/v1/organ/gene-bank/repeller": "gene_repeller_check",
                "/v1/organ/blackbox/append": "blackbox_append",
                "/v1/organ/consolidate": "consolidate",
                "/v1/organ/holo/verify": "holo_verify",
                "/v1/organ/holo/receive-shard": "holo_receive_shard",
                "/v1/organ/pain-check": "pain_check",
                "/v1/organ/seal/sign": "seal_sign",
                "/v1/organ/seal/verify": "seal_verify",
                "/v1/organ/trinity/drift-audit": "trinity_drift_audit",
                "/v1/organ/trinity/harvest": "trinity_harvest",
                "/v1/organ/memory-purge": "memory_purge",
            }
            mapped_act = organ_route_map.get(path)
            if mapped_act:
                res_o = org.dispatch(mapped_act, **body)
                code_o = 200 if res_o.get("ok") else int(res_o.get("status") or 400)
                return code_o, res_o
            return 404, {"ok": False, "error": f"unknown_organ_route:{path}"}

        # --- CHIMERA-PROMETHEUS POST routes ---
        if path.startswith("/v1/prometheus/"):
            pr = self.prometheus
            route_map = {
                "/v1/prometheus/axioms/check": "axiom_check",
                "/v1/prometheus/axioms/record": "axiom_record",
                "/v1/prometheus/epoch/seal": "epoch_seal",
                "/v1/prometheus/epoch/verify": "epoch_verify",
                "/v1/prometheus/epoch/soak/acquire": "soak_acquire",
                "/v1/prometheus/epoch/soak/release": "soak_release",
                "/v1/prometheus/epoch/promote": "epoch_promote",
                "/v1/prometheus/epoch/worktrees": "worktrees",
                "/v1/prometheus/oracle/probe": "oracle_probe",
                "/v1/prometheus/oracle/phantom-probe": "phantom_probe",
                "/v1/prometheus/oracle/speculate": "oracle_speculate",
                "/v1/prometheus/ghost/read": "ghost_read",
                "/v1/prometheus/ghost/ingest": "ghost_ingest",
            }
            if path == "/v1/prometheus/dispatch":
                act_p = str(body.get("action") or "status").strip().lower()
                res_p = pr.dispatch(act_p, **{k: v for k, v in body.items() if k != "action"})
            elif path in route_map:
                act_p = route_map[path]
                res_p = pr.dispatch(act_p, **body)
            else:
                return 404, {"ok": False, "error": f"unknown_prometheus_route:{path}"}
            if act_p == "ghost_ingest" and res_p.get("ok") and res_p["ingested"] > 0:
                try:
                    self._observe_activity("prometheus.ghost_ingest", True, res_p["ingested"])
                except Exception:
                    pass  # A telemetry failure must preserve the completed ingest response.
            return (200 if res_p.get("ok") else 400), res_p

        # --- CHIMERA-MYCELIUM (3-Node Sovereign Mesh & Mode Switch) POST routes ---
        if path.startswith("/v1/topology/"):
            mm = self.mycelium
            is_lb = client_ip in ("127.0.0.1", "::1", "localhost")
            hdr_ci = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            tok = hdr_ci.get("x-chimera-peer-auth") or hdr_ci.get("authorization")
            if path == "/v1/topology/relay":
                if not mm.verify_peer_auth(tok, is_loopback=is_lb):
                    return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
                hop = int(hdr_ci.get("x-chimera-relay-hop") or body.get("hop_count") or 0)
                res_m = mm.relay_to_peer(
                    target_peer=str(body.get("target_peer") or ""),
                    method=str(body.get("method") or "GET"),
                    path=str(body.get("path") or "/.well-known/chimera.json"),
                    payload=body.get("payload") if isinstance(body.get("payload"), dict) else None,
                    timeout_s=float(body.get("timeout_s") or 3.5),
                    hop_count=hop,
                )
                return (200 if res_m.get("ok") else int(res_m.get("status") or 403)), res_m
            if path == "/v1/topology/teleport/receive":
                if not mm.verify_peer_auth(tok, is_loopback=is_lb):
                    return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
                res_m = mm.apply_teleport_capsule(body.get("capsule") if isinstance(body.get("capsule"), dict) else body)
                return (200 if res_m.get("ok") else int(res_m.get("status") or 403)), res_m
            if path == "/v1/topology/wake":
                if not mm.verify_peer_auth(tok, is_loopback=is_lb):
                    return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
                res_m = mm.wake_peer(
                    name=str(body.get("name") or body.get("peer") or ""),
                    mac=str(body.get("mac") or ""),
                    lan_ip=str(body.get("lan_ip") or ""),
                    broadcast_ip=str(body.get("broadcast_ip") or ""),
                    port=int(body.get("port") or 9),
                    relay_via_hub=bool(body.get("relay_via_hub", is_lb)),
                    source_ip=str(body.get("source_ip") or ""),
                    burst_count=int(body.get("burst_count") or 3),
                    send_l2_raw=bool(body.get("send_l2_raw", False)),
                    l2_interface=str(body.get("l2_interface") or ""),
                    verify_alive=bool(body.get("verify_alive", False)),
                    verify_timeout_s=float(body.get("verify_timeout_s") or 45.0),
                    escalate_hardware=bool(body.get("escalate_hardware", False)),
                    hard_reset=bool(body.get("hard_reset", False)),
                    dry_run=bool(body.get("dry_run", False)),
                )
                return (200 if res_m.get("ok") else 400), res_m
            if path == "/v1/topology/hold-and-wake":
                if not mm.verify_peer_auth(tok, is_loopback=is_lb):
                    return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
                res_m = mm.hold_and_wake_peer(
                    name=str(body.get("name") or body.get("peer") or ""),
                    verify_timeout_s=float(body.get("verify_timeout_s") or 45.0),
                    verify_interval_s=float(body.get("verify_interval_s") or 1.0),
                    escalate_hardware=bool(body.get("escalate_hardware", False)),
                    dry_run=bool(body.get("dry_run", False)),
                )
                return (200 if res_m.get("ok") else 400), res_m
            if path == "/v1/topology/remote-power":
                if not mm.verify_peer_auth(tok, is_loopback=is_lb):
                    return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
                res_m = mm.remote_power_control(
                    action=str(body.get("action") or body.get("op") or "status"),
                    target_peer=str(body.get("target_peer") or body.get("peer") or body.get("name") or ""),
                    force=bool(body.get("force", False)),
                    verify_timeout_s=float(body.get("verify_timeout_s") or 45.0),
                    idle_threshold_s=float(body.get("idle_threshold_s") or 900.0),
                    enable_auto_sleep=body.get("enable_auto_sleep"),
                    delay_s=float(body.get("delay_s") if body.get("delay_s") is not None else 1.5),
                    dry_run=bool(body.get("dry_run", False)),
                )
                return (200 if res_m.get("ok") else int(res_m.get("status") or 400)), res_m
            if path == "/v1/topology/remote-control":
                if not mm.verify_peer_auth(tok, is_loopback=is_lb):
                    return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
                res_m = mm.remote_control(
                    op=str(body.get("op") or body.get("action") or "windows"),
                    target_peer=str(body.get("target_peer") or body.get("peer") or ""),
                    payload=body,
                    timeout_s=float(body.get("timeout_s") or 20.0),
                )
                return (200 if res_m.get("ok") else int(res_m.get("status") or 400)), res_m
            # Local operator control mutations are STRICTLY loopback-only!
            if not is_lb:
                return 403, {"ok": False, "error": "loopback_only"}
            topo_map = {
                "/v1/topology/mode": "set_mode",
                "/v1/topology/peer/register": "register_peer",
                "/v1/topology/peer/remove": "remove_peer",
                "/v1/topology/probe": "probe",
                "/v1/topology/solar-plan": "solar_plan",
                "/v1/topology/teleport/sync": "teleport_sync",
                "/v1/topology/spore/pull": "spore_pull",
                "/v1/topology/cold-vault/snapshot": "cold_vault",
                "/v1/topology/elastic-forge": "elastic_forge",
                "/v1/topology/elastic-sleep": "elastic_sleep",
                "/v1/topology/hold-and-wake": "hold_and_wake",
                "/v1/topology/necromancer": "configure_necromancer",
            }
            if path == "/v1/topology/dispatch":
                act_m = str(body.get("action") or "status").strip().lower()
                res_m = mm.dispatch(act_m, **{k: v for k, v in body.items() if k != "action"})
            elif path in topo_map:
                act_m = topo_map[path]
                res_m = mm.dispatch(act_m, **body)
            else:
                return 404, {"ok": False, "error": f"unknown_topology_route:{path}"}
            self._invalidate_pulse()
            try:
                op_lbl = f"MYCELIUM_{act_m.upper()}"
                det = str(
                    res_m.get("mode")
                    or res_m.get("selected_node")
                    or res_m.get("route")
                    or res_m.get("snapshot_file")
                    or res_m.get("error")
                    or f"up={res_m.get('reachable_count', '')}"
                )[:72]
                self.daemon.record_flow(
                    "sync",
                    mm.node_name,
                    "mycelium-mesh",
                    op_lbl,
                    elapsed_ms=float(res_m.get("rtt_ms") or res_m.get("elapsed_ms") or 0.0),
                    detail=det,
                    ok=bool(res_m.get("ok")),
                )
            except Exception:
                pass
            return (200 if res_m.get("ok") else int(res_m.get("status") or 400)), res_m

        # --- CHIMERA-HYPERION (6-Organ 3-Node Evolutionary Fabric) POST routes ---
        if path.startswith("/v1/hyperion/"):
            hy = self.hyperion
            mm = self.mycelium
            is_lb = client_ip in ("127.0.0.1", "::1", "localhost")
            hdr_ci = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            tok = hdr_ci.get("x-chimera-peer-auth") or hdr_ci.get("authorization")
            # Authenticated federated peer execution endpoints (also callable from loopback)
            peer_exec_map = {
                "/v1/hyperion/bifrost/exec": "bifrost_exec",
                "/v1/hyperion/continuum/receive": "continuum_receive",
                "/v1/hyperion/darwin/exec": "darwin_exec",
                "/v1/hyperion/cas/put": "cas_put",
                "/v1/hyperion/hydra/fetch": "hydra_fetch",
            }
            local_ctrl_map = {
                "/v1/hyperion/bifrost/verify": "bifrost_verify",
                "/v1/hyperion/continuum/capture": "continuum_capture",
                "/v1/hyperion/continuum/push": "continuum_push",
                "/v1/hyperion/darwin/run": "darwin_run",
                "/v1/hyperion/hydra/grid": "hydra_grid",
                "/v1/hyperion/hydra/offload": "hydra_offload",
                "/v1/hyperion/immune/distill": "immune_distill",
                "/v1/hyperion/immune/pull": "immune_pull",
                "/v1/hyperion/benchmark": "benchmark",
            }
            if path in peer_exec_map:
                if not is_lb and not mm.verify_peer_auth(tok, is_loopback=False):
                    return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
                act_h = peer_exec_map[path]
                res_h = hy.dispatch(act_h, **body)
            elif path in local_ctrl_map or path == "/v1/hyperion/dispatch":
                if not is_lb:
                    return 403, {"ok": False, "error": "loopback_only"}
                if path == "/v1/hyperion/dispatch":
                    act_h = str(body.get("action") or "status").strip().lower()
                    res_h = hy.dispatch(act_h, **{k: v for k, v in body.items() if k != "action"})
                else:
                    act_h = local_ctrl_map[path]
                    res_h = hy.dispatch(act_h, **body)
            else:
                return 404, {"ok": False, "error": f"unknown_hyperion_route:{path}"}
            try:
                det_h = str(
                    res_h.get("executed_on")
                    or res_h.get("route")
                    or res_h.get("recommended_browser_node")
                    or res_h.get("digest")
                    or res_h.get("error")
                    or "ok"
                )[:72]
                self.daemon.record_flow(
                    "sync",
                    mm.node_name,
                    "hyperion-6x",
                    f"HYPERION_{act_h.upper()}",
                    elapsed_ms=float(res_h.get("total_ms") or res_h.get("elapsed_ms") or res_h.get("rtt_ms") or 0.0),
                    detail=det_h,
                    ok=bool(res_h.get("ok")),
                )
            except Exception:
                pass
            return (200 if res_h.get("ok") else int(res_h.get("status") or 400)), res_h

        # --- CHIMERA SILICON NECROMANCY POST routes ---
        if path.startswith("/v1/silicon/"):
            sf = self.silicon_fabric
            mm = self.mycelium
            is_lb = client_ip in ("127.0.0.1", "::1", "localhost")
            hdr_ci_s = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            tok_s = hdr_ci_s.get("x-chimera-peer-auth") or hdr_ci_s.get("authorization")
            if path == "/v1/silicon/honeypot":
                if not is_lb and not mm.verify_peer_auth(tok_s, is_loopback=False):
                    return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
                res_s = sf.dispatch("honeypot", **body)
                return 200, res_s
            if not is_lb:
                return 403, {"ok": False, "error": "loopback_only"}
            silicon_map = {
                "/v1/silicon/evolve": "evolve",
                "/v1/silicon/exocortex/stash": "stash",
                "/v1/silicon/exocortex/restore": "restore",
                "/v1/silicon/exocortex/evacuate": "evacuate",
                "/v1/silicon/reflex": "reflex",
            }
            if path.startswith("/v1/silicon/stream/"):
                if getattr(self, "_silicon_exocortex", None) is None:
                    from .silicon_stream import SiliconExocortexEngine

                    self._silicon_exocortex = SiliconExocortexEngine(node_name=mm.node_name)
                sx = self._silicon_exocortex
                if path == "/v1/silicon/stream/route":
                    return 200, sx.route(body)
                if path == "/v1/silicon/stream/evict-cache":
                    res_e = sx.evict_cache(body)
                    return (200 if res_e.get("ok") else 400), res_e
                if path == "/v1/silicon/stream/gemm":
                    res_g = sx.exocortex_gemm(body)
                    return (200 if res_g.get("ok") else 400), res_g
                if path == "/v1/silicon/stream/blob":
                    import base64 as _b64

                    bkey = str(body.get("key") or "").strip()
                    bdata = str(body.get("data_b64") or "")
                    if not bkey or not bdata:
                        return 400, {"ok": False, "error": "missing_key_or_data_b64"}
                    res_bp = sx.blob_put(bkey, _b64.b64decode(bdata))
                    return (200 if res_bp.get("ok") else 400), res_bp
                return 404, {"ok": False, "error": f"unknown_silicon_route:{path}"}
            if path == "/v1/silicon/dispatch":
                act_s = str(body.get("action") or "status").strip().lower()
                res_s = sf.dispatch(act_s, **{k: v for k, v in body.items() if k != "action"})
            elif path in silicon_map:
                act_s = silicon_map[path]
                res_s = sf.dispatch(act_s, **body)
            else:
                return 404, {"ok": False, "error": f"unknown_silicon_route:{path}"}
            try:
                self.daemon.record_flow(
                    "compute",
                    mm.node_name,
                    "silicon-fabric",
                    f"SILICON_{act_s.upper()}",
                    detail=str(res_s.get("state") or res_s.get("slab_id") or f"0diff={res_s.get('total_0_diff_kernels', '')}")[:72],
                    ok=bool(res_s.get("ok")),
                )
            except Exception:
                pass
            return (200 if res_s.get("ok") else 400), res_s

        # --- CHIMERA WINDOWS AGENT TURBO EXOSKELETON POST routes (lazy, 0 B boot RSS) ---
        if path.startswith("/v1/turbo/"):
            mm = self.mycelium
            hdr_ci_tp = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            is_local_tp = _is_trusted_operator_host(hdr_ci_tp.get("host") or "", client_ip=client_ip)
            tok_tp = hdr_ci_tp.get("x-chimera-peer-auth") or hdr_ci_tp.get("authorization")
            if not is_local_tp and not mm.verify_peer_auth(tok_tp, is_loopback=False):
                return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
            if path == "/v1/turbo/hydra-sweep":
                from .win_agent_turbo import get_hydra_exorcist
                res_h = get_hydra_exorcist().sweep_background_hogs(
                    dry_run=bool(body.get("dry_run", False)),
                    min_ws_mb=float(body.get("min_ws_mb", 40.0)),
                )
                return 200, res_h
            if path == "/v1/turbo/hydra-restore":
                from .win_agent_turbo import get_hydra_exorcist
                return 200, get_hydra_exorcist().restore_all()
            if path == "/v1/turbo/crystal":
                from .win_agent_turbo import CrossAgentBrain
                res_c = CrossAgentBrain().publish_finding(
                    source_agent=str(body.get("source_agent") or "antigravity"),
                    repo=str(body.get("repo") or "."),
                    topic=str(body.get("topic") or "finding"),
                    summary=str(body.get("summary") or ""),
                    files=list(body.get("files") or []),
                    symbols=list(body.get("symbols") or []),
                    confidence=float(body.get("confidence", 0.95)),
                )
                return 200, res_c
            if path in ("/v1/turbo/vram-index", "/v1/turbo/vram-search", "/v1/turbo/vram-yield"):
                if getattr(self, "_vram_agent_index", None) is None:
                    from .vram_agent_index import VramAgentIndex
                    self._vram_agent_index = VramAgentIndex()
                vi = self._vram_agent_index
                if path == "/v1/turbo/vram-index":
                    res_v = vi.index_repo(
                        str(body.get("repo") or "."),
                        max_file_kb=int(body.get("max_file_kb", 512)),
                        max_files=int(body.get("max_files", 2500)),
                    )
                    return (200 if res_v.get("ok") else 400), res_v
                if path == "/v1/turbo/vram-search":
                    res_v = vi.search(
                        str(body.get("query") or ""),
                        max_hits=int(body.get("max_hits", 30)),
                        case_sensitive=bool(body.get("case_sensitive", False)),
                    )
                    return (200 if res_v.get("ok") else 400), res_v
                return 200, vi.yield_vram()
            if path.startswith("/v1/turbo/swarm/"):
                from .swarm_concurrency import ast_three_way_merge, get_swarm_concurrency_hub
                hub = get_swarm_concurrency_hub()
                if path == "/v1/turbo/swarm/worktree-seed":
                    return 200, hub.refs_swarm.seed_base(str(body.get("repo") or "."), max_files=int(body.get("max_files", 2000)))
                if path == "/v1/turbo/swarm/worktree-spawn":
                    return 200, hub.refs_swarm.spawn_agent_worktree(str(body.get("base_dir") or ""), str(body.get("agent_id") or "agent"))
                if path == "/v1/turbo/swarm/worktree-cleanup":
                    return 200, {"ok": hub.refs_swarm.cleanup_worktree(str(body.get("worktree") or ""))}
                if path == "/v1/turbo/swarm/ast-merge":
                    return 200, ast_three_way_merge(str(body.get("base") or ""), str(body.get("branch_a") or ""), str(body.get("branch_b") or ""))
                if path == "/v1/turbo/swarm/kv-converge":
                    return 200, hub.kv_converger.converge(list(body.get("messages") or []), swarm_group=str(body.get("swarm_group") or "default"))
                if path == "/v1/turbo/swarm/symbol-lease":
                    return 200, hub.symbol_leases.acquire_symbol(
                        agent_id=str(body.get("agent_id") or "agent"),
                        repo=str(body.get("repo") or "."),
                        rel_path=str(body.get("rel_path") or ""),
                        symbol=str(body.get("symbol") or ""),
                        start_line=int(body.get("start_line") or 0),
                        end_line=int(body.get("end_line") or 0),
                        ttl_s=float(body.get("ttl_s") or 45.0),
                    )
                if path == "/v1/turbo/swarm/symbol-delta":
                    return 200, hub.symbol_leases.release_and_broadcast_delta(
                        agent_id=str(body.get("agent_id") or "agent"),
                        repo=str(body.get("repo") or "."),
                        rel_path=str(body.get("rel_path") or ""),
                        symbol=str(body.get("symbol") or ""),
                        delta_summary=str(body.get("delta_summary") or ""),
                    )
                if path == "/v1/turbo/swarm/symbol-drain":
                    return 200, {
                        "ok": True,
                        "deltas": hub.symbol_leases.drain_sibling_deltas(
                            agent_id=str(body.get("agent_id") or "agent"),
                            repo=str(body.get("repo") or "."),
                            rel_path=str(body.get("rel_path") or ""),
                        ),
                    }
                if path == "/v1/turbo/swarm/route":
                    return 200, hub.thermostat.evaluate_route(
                        workload=str(body.get("workload") or "code_search"),
                        active_agents=int(body.get("active_agents") or 1),
                        commit_override_pct=body.get("commit_override_pct"),
                        auto_hydra=bool(body.get("auto_hydra", False)),
                    )
                return 404, {"ok": False, "error": f"unknown_swarm_route:{path}"}
            return 404, {"ok": False, "error": f"unknown_turbo_route:{path}"}

        # --- CHIMERA S6-S12 POST routes (lazy, 0 B boot RSS) ---
        if (
            path.startswith("/v1/autopoiesis/")
            or path.startswith("/v1/tquota/")
            or path.startswith("/v1/agy/")
            or path.startswith("/v1/ssd/")
            or path.startswith("/v1/retrieval/")
            or path.startswith("/v1/autonomy/")
            or path.startswith("/v1/exoskeleton/")
        ):
            mm = self.mycelium
            hdr_ci_ap = {str(k).lower(): v for k, v in (headers.items() if hasattr(headers, "items") else [])}
            is_local_ap = _is_trusted_operator_host(hdr_ci_ap.get("host") or "", client_ip=client_ip)
            tok_ap = hdr_ci_ap.get("x-chimera-peer-auth") or hdr_ci_ap.get("authorization")
            from .peer_guard import verify_peer_auth as _pg_verify_peer_auth_p
            _pg_ok_ap = bool(tok_ap) and _pg_verify_peer_auth_p(tok_ap)
            if not is_local_ap and not _pg_ok_ap and not mm.verify_peer_auth(tok_ap, is_loopback=False):
                return 403, {"ok": False, "error": "peer_auth_denied_or_sovereign_island"}
            if path == "/v1/autopoiesis/morph":
                from .autopoiesis_engine import get_autopoiesis_hub
                return 200, get_autopoiesis_hub().morph.evaluate_and_morph(
                    app_override=body.get("app_override"),
                    remote_session_active=bool(body.get("remote_session_active", False)),
                    vram_index=getattr(self, "_vram_agent_index", None),
                    apply_actions=bool(body.get("apply_actions", True)),
                )
            if path == "/v1/autopoiesis/propose":
                from .autopoiesis_engine import get_autopoiesis_hub
                return 200, get_autopoiesis_hub().darwin_loop.evaluate_proposal(
                    proposal_id=str(body.get("proposal_id") or f"prop_{int(time.time())}"),
                    target_organ=str(body.get("target_organ") or "unknown"),
                    pain_metric=str(body.get("pain_metric") or "latency"),
                    tests_100pct=bool(body.get("tests_100pct", False)),
                    rss_mib=float(body.get("rss_mib", 99.0)),
                    speedup_pct=float(body.get("speedup_pct", 0.0)),
                    law2_zero_choke=bool(body.get("law2_zero_choke", False)),
                    summary=str(body.get("summary") or ""),
                )
            if path == "/v1/autopoiesis/sync-crystal":
                from .autopoiesis_engine import get_autopoiesis_hub
                return 200, get_autopoiesis_hub().mesh_akashic.merge_remote_crystal(
                    body.get("crystal") or {},
                    source_node=str(body.get("source_node") or "peer"),
                )
            if path == "/v1/tquota/diet":
                from .tquota_outer_ring import get_tquota_outer_hub
                return 200, get_tquota_outer_hub().diet.compact_messages(
                    list(body.get("messages") or []),
                    keep_tail=int(body.get("keep_tail", 4)),
                )
            if path == "/v1/tquota/advise":
                from .tquota_outer_ring import advise_pareto_tquota_effort
                return 200, advise_pareto_tquota_effort(
                    body.get("payload") or body,
                    inflight_swarm=int(body.get("inflight_swarm", 1)),
                    rate_limit_pressure=bool(body.get("rate_limit_pressure", False)),
                )
            if path == "/v1/agy/codex-hand":
                from ..omega_spine.agy_quota_slayer import get_agy_quota_slayer
                return 200, get_agy_quota_slayer().codex_hand.run_task(
                    task=str(body.get("task") or ""),
                    mode=str(body.get("mode") or "scout"),
                    repo=str(body.get("repo") or ""),
                    files=list(body.get("files") or []),
                    model=str(body.get("model") or "gpt-6.2-sol"),
                    timeout_s=float(body.get("timeout_s") or 45.0),
                )
            if path == "/v1/agy/dom-distill":
                from ..omega_spine.agy_quota_slayer import distill_url_zero_vision
                return 200, distill_url_zero_vision(
                    str(body.get("url") or ""),
                    max_chars=int(body.get("max_chars") or 2400),
                    timeout_s=float(body.get("timeout_s") or 8.0),
                )
            if path == "/v1/ssd/guillotine":
                from .ssd_immortality import get_ssd_immortality_hub
                return 200, get_ssd_immortality_hub().guillotine.scan(
                    apply=bool(body.get("apply", True)),
                )
            if path == "/v1/ssd/migrate":
                from .ssd_immortality import get_ssd_immortality_hub
                return 200, get_ssd_immortality_hub().mirage.migrate_unlocked(
                    ids=list(body.get("ids") or []) or None,
                    groups=list(body.get("groups") or []) or None,
                    min_mb=float(body.get("min_mb") or 0.0),
                    dry_run=bool(body.get("dry_run", True)),
                )
            if path == "/v1/retrieval/l0/mount":
                from .vram_live_twin import get_vram_live_twin
                return 200, get_vram_live_twin().mount(
                    str(body.get("repo") or ""),
                    start_watcher=bool(body.get("start_watcher", True)),
                )
            if path == "/v1/retrieval/l0/search":
                from .vram_live_twin import get_vram_live_twin
                res_l0 = get_vram_live_twin().search_literal(
                    str(body.get("query") or ""),
                    path_prefix=str(body.get("path") or ""),
                    ignore_case=bool(body.get("ignore_case", False)),
                    max_hits=int(body.get("max_hits") or 30),
                )
                return 200, (res_l0 or {"ok": False, "error": "l0_twin_unmounted_or_short_query"})
            if path == "/v1/retrieval/l0/skeleton":
                from ..omega_spine.hyper_retrieval import build_ast_skeleton_focus
                fp_sk = Path(str(body.get("path") or ""))
                if not fp_sk.is_file():
                    return 404, {"ok": False, "error": "file_not_found"}
                return 200, build_ast_skeleton_focus(
                    fp_sk,
                    focus_symbols=list(body.get("focus_symbols") or []),
                    max_bytes=int(body.get("max_bytes") or 7200),
                )
            if path == "/v1/retrieval/l1/index":
                from .mesh_retrieval_fabric import get_mesh_retrieval_fabric
                return 200, get_mesh_retrieval_fabric().l1.index_repo(
                    str(body.get("repo") or ""),
                    max_files=int(body.get("max_files") or 800),
                )
            if path == "/v1/retrieval/l1/search":
                from .mesh_retrieval_fabric import get_mesh_retrieval_fabric
                fab = get_mesh_retrieval_fabric()
                if fab.l1._stats["chunks_indexed"] == 0 and body.get("repo"):
                    fab.l1.index_repo(str(body.get("repo")))
                return 200, fab.l1.search(
                    str(body.get("query") or ""),
                    top_k=int(body.get("top_k") or 5),
                    include_callgraph=bool(body.get("include_callgraph", True)),
                )
            if path == "/v1/retrieval/l1/callgraph":
                from .mesh_retrieval_fabric import get_mesh_retrieval_fabric
                return 200, get_mesh_retrieval_fabric().l1.callgraph_hops(
                    str(body.get("symbol") or ""),
                    hops=int(body.get("hops") or 3),
                )
            if path == "/v1/retrieval/l1/sync-delta":
                from .mesh_retrieval_fabric import get_mesh_retrieval_fabric
                return 200, get_mesh_retrieval_fabric().l1.sync_delta(list(body.get("files") or []))
            if path == "/v1/retrieval/l2/ingest":
                from .mesh_retrieval_fabric import get_mesh_retrieval_fabric
                return 200, get_mesh_retrieval_fabric().l2.ingest_episodic(list(body.get("items") or []))
            if path == "/v1/retrieval/l2/ingest-local":
                from .mesh_retrieval_fabric import get_mesh_retrieval_fabric
                rp_l2 = Path(str(body.get("repo"))) if body.get("repo") else None
                return 200, get_mesh_retrieval_fabric().l2.ingest_local_crystals_and_tasks(rp_l2)
            if path == "/v1/retrieval/l2/query":
                from .mesh_retrieval_fabric import get_mesh_retrieval_fabric
                return 200, get_mesh_retrieval_fabric().l2.query(
                    str(body.get("query") or ""),
                    scope=str(body.get("scope") or "all"),
                    limit=int(body.get("limit") or 6),
                )
            if path == "/v1/retrieval/l2/stub-index":
                from .mesh_retrieval_fabric import get_mesh_retrieval_fabric
                mods = list(body.get("modules") or []) or None
                return 200, get_mesh_retrieval_fabric().l2.index_dependency_stubs(mods)
            if path == "/v1/retrieval/l2/web-put":
                from .mesh_retrieval_fabric import get_mesh_retrieval_fabric
                return 200, get_mesh_retrieval_fabric().l2.put_web_doc(
                    str(body.get("url") or ""),
                    title=str(body.get("title") or ""),
                    distilled_text=str(body.get("text") or ""),
                    source_node=str(body.get("source_node") or ""),
                )
            if path == "/v1/autonomy/reflex/record":
                from ..omega_spine.reflex_autonomy import get_reflex_autonomy_hub
                return 200, get_reflex_autonomy_hub().reflex.record_trajectory(
                    str(body.get("name") or ""),
                    list(body.get("steps") or []),
                    succeeded=bool(body.get("succeeded", True)),
                    params=list(body.get("params") or []),
                )
            if path == "/v1/autonomy/reflex/run":
                from ..omega_spine.reflex_autonomy import get_reflex_autonomy_hub
                return 200, get_reflex_autonomy_hub().reflex.run_macro(
                    str(body.get("name") or ""),
                    repo=str(body.get("repo") or ""),
                    params=dict(body.get("params") or {}),
                )
            if path == "/v1/autonomy/doctor/heal":
                from ..omega_spine.reflex_autonomy import get_reflex_autonomy_hub
                return 200, get_reflex_autonomy_hub().doctor.heal_file(
                    str(body.get("file_path") or ""),
                    str(body.get("error_text") or ""),
                    verify_cmd=list(body.get("verify_cmd") or []) or None,
                    dry_run=bool(body.get("dry_run", False)),
                )
            if path == "/v1/autonomy/scout":
                from ..omega_spine.reflex_autonomy import get_reflex_autonomy_hub
                return 200, get_reflex_autonomy_hub().scout.scout(
                    str(body.get("query") or ""),
                    repo=str(body.get("repo") or "."),
                    urls=list(body.get("urls") or []) or None,
                    max_bytes=int(body.get("max_bytes") or 2048),
                    include_l2=bool(body.get("include_l2", True)),
                )
            if path == "/v1/autonomy/switchboard/dispatch":
                from .autonomy_ladder import get_autonomy_ladder_hub
                return 200, get_autonomy_ladder_hub().switchboard.dispatch(
                    str(body.get("lane") or "scout"),
                    str(body.get("payload") or body.get("task") or ""),
                    frame_id=str(body.get("frame_id") or ""),
                    dry_run=bool(body.get("dry_run", True)),
                )
            if path == "/v1/autonomy/frame/create":
                from .autonomy_ladder import get_autonomy_ladder_hub
                return 200, get_autonomy_ladder_hub().frames.create_frame(
                    goal=str(body.get("goal") or ""),
                    repo=str(body.get("repo") or ""),
                    pinned_symbols=list(body.get("pinned_symbols") or []),
                    contract=str(body.get("contract") or "diff+json"),
                    parent_context_tokens=int(body.get("parent_context_tokens") or 0),
                )
            if path == "/v1/autonomy/frame/sibling":
                from .autonomy_ladder import get_autonomy_ladder_hub
                return 200, get_autonomy_ladder_hub().frames.post_sibling_note(
                    str(body.get("frame_id") or ""),
                    agent=str(body.get("agent") or "worker"),
                    kind=str(body.get("kind") or "fact"),
                    note=str(body.get("note") or ""),
                )
            if path == "/v1/autonomy/frame/capsule":
                from .autonomy_ladder import get_autonomy_ladder_hub
                return 200, get_autonomy_ladder_hub().frames.seal_mutation_capsule(
                    str(body.get("frame_id") or ""),
                    lane=str(body.get("lane") or "worker"),
                    tier_used=str(body.get("tier_used") or "T0"),
                    files_changed=list(body.get("files_changed") or []),
                    tests_passed=bool(body.get("tests_passed", False)),
                    git_diff_text=str(body.get("git_diff_text") or ""),
                    findings=list(body.get("findings") or []),
                )
            if path == "/v1/autonomy/arena/race":
                from .autonomy_ladder import get_autonomy_ladder_hub
                return 200, get_autonomy_ladder_hub().arena.race_candidates(
                    base_file_path=str(body.get("base_file_path") or ""),
                    candidates=list(body.get("candidates") or []),
                    test_code=body.get("test_code"),
                )
            if path == "/v1/autonomy/escalate":
                from .autonomy_ladder import get_autonomy_ladder_hub
                return 200, get_autonomy_ladder_hub().escalate(
                    kind=str(body.get("kind") or "scout"),
                    query_or_error=str(body.get("query") or body.get("error_text") or ""),
                    repo=str(body.get("repo") or ""),
                    file_path=str(body.get("file_path") or ""),
                    macro_name=str(body.get("macro_name") or ""),
                    lane=str(body.get("lane") or "scout"),
                    allow_t2_live=bool(body.get("allow_t2_live", False)),
                )
            if path == "/v1/exoskeleton/context":
                from ..omega_spine.hyper_verbs import context_for_intent
                return 200, context_for_intent(
                    str(body.get("intent") or body.get("query") or ""),
                    repo=str(body.get("repo") or "."),
                    max_bytes=int(body.get("max_bytes") or 3200),
                )
            if path == "/v1/exoskeleton/edit-prove":
                from ..omega_spine.hyper_verbs import edit_and_prove
                return 200, edit_and_prove(
                    str(body.get("repo") or "."),
                    list(body.get("edits") or []),
                    tests=list(body.get("tests") or []) or None,
                    auto_heal=bool(body.get("auto_heal", True)),
                    rollback_on_fail=bool(body.get("rollback_on_fail", True)),
                )
            if path == "/v1/exoskeleton/verify-ship":
                from ..omega_spine.hyper_verbs import verify_and_ship
                return 200, verify_and_ship(
                    str(body.get("repo") or "."),
                    tests=list(body.get("tests") or []) or None,
                    epoch=body.get("epoch"),
                    stage=bool(body.get("stage", False)),
                )
            if path == "/v1/exoskeleton/zygote/run":
                from .speculative_zygote import get_speculative_executor
                return 200, get_speculative_executor().zygote.run_tests(
                    str(body.get("repo") or "."),
                    list(body.get("pytest_args") or []),
                    edited_files=list(body.get("edited_files") or []) or None,
                    use_proof_cache=bool(body.get("use_proof_cache", True)),
                )
            if path == "/v1/exoskeleton/time-travel/snapshot":
                from .time_travel_cow import get_time_travel_workspace
                return 200, get_time_travel_workspace().snapshot(
                    str(body.get("repo") or "."),
                    list(body.get("files") or []),
                    label=str(body.get("label") or "manual"),
                )
            if path == "/v1/exoskeleton/time-travel/rollback":
                from .time_travel_cow import get_time_travel_workspace
                return 200, get_time_travel_workspace().rollback(str(body.get("snapshot_id") or ""))
            if path == "/v1/exoskeleton/pipe/start":
                from .win_named_pipe_ipc import ensure_spine_named_pipe
                srv = ensure_spine_named_pipe()
                return 200, srv.status()
            if path == "/v1/exoskeleton/darwin/audit":
                from .screensaver_darwin import get_screensaver_darwin
                return 200, get_screensaver_darwin().run_idle_audit(force=bool(body.get("force", False)))
            return 404, {"ok": False, "error": f"unknown_s6_route:{path}"}

        # --- CHIMERA-NCM POST routes ---
        if path.startswith("/v1/ncm/"):
            if not self._cartridge_enabled.get("ncm", True):
                return 503, {"error": "cartridge_disabled:ncm"}
            nc = self.ncm
            ncm_map = {
                "/v1/ncm/pyramid": "pyramid_survey",
                "/v1/ncm/pyramid/zoom": "pyramid_zoom",
                "/v1/ncm/precog": "precog_speculate",
                "/v1/ncm/vsa-rvq": "rvq_encode",
                "/v1/ncm/concept-wire": "wire_simulate",
                "/v1/ncm/macro-swarm": "macro_swarm_ab",
                "/v1/ncm/adaptive": "adaptive_ab",
                "/v1/ncm/artillery": "artillery_plan",
            }
            if path == "/v1/ncm/dispatch":
                act_n = str(body.get("action") or "status").strip().lower()
                res_n = nc.dispatch(act_n, **{k: v for k, v in body.items() if k != "action"})
            elif path in ncm_map:
                res_n = nc.dispatch(ncm_map[path], **body)
            else:
                return 404, {"ok": False, "error": f"unknown_ncm_route:{path}"}
            return (200 if res_n.get("ok") else 400), res_n

        # --- CHIMERA-FRONTIER POST routes ---
        if path.startswith("/v1/frontier/"):
            if not self._cartridge_enabled.get("frontier", True):
                return 503, {"error": "cartridge_disabled:frontier"}
            fr = self.frontier
            fr_map = {
                "/v1/frontier/evaluate": "evaluate_all",
                "/v1/frontier/ozaki-solve": "ozaki_solve",
                "/v1/frontier/egraph": "egraph_ab",
                "/v1/frontier/tropical": "tropical_ab",
                "/v1/frontier/tala/ab": "tala_ab",
                "/v1/frontier/tala/spine": "tala_spine",
                "/v1/frontier/tala/object": "tala_object",
                "/v1/frontier/tala/facts": "tala_facts",
                "/v1/frontier/tala/exchange": "tala_exchange",
                "/v1/frontier/tala/search": "tala_search",
                "/v1/frontier/tala/scores": "tala_scores",
                "/v1/frontier/tala/cache-budget": "tala_cache_budget",
                "/v1/frontier/tala/infer": "tala_infer",
            }
            if path == "/v1/frontier/activation":
                res_f = fr.set_activation(
                    mode=str(body.get("mode") or ""),
                    operator_authorized=body.get("operator_authorized", False) is True,
                    tiers=body.get("tiers"),
                    reason=str(body.get("reason") or "operator_request"),
                )
                if res_f.get("ok"):
                    self.write_beacons()
            elif path == "/v1/frontier/dispatch":
                act_f = str(body.get("action") or "status").strip().lower()
                res_f = fr.dispatch(act_f, **{k: v for k, v in body.items() if k != "action"})
                if act_f in ("set_activation", "law6_rss_guard") and res_f.get("ok"):
                    self.write_beacons()
            elif path in fr_map:
                res_f = fr.dispatch(fr_map[path], **body)
            else:
                return 404, {"ok": False, "error": f"unknown_frontier_route:{path}"}
            if res_f.get("ok"):
                return 200, res_f
            return (403 if res_f.get("error") == "operator_authorization_required" else 400), res_f

        # --- v20 CHIMERA-COSMOS POST routes ---
        if path.startswith("/v1/cosmos/"):
            if not self._cartridge_enabled.get("cosmos_entity", True):
                return 503, {"error": "cartridge_disabled:cosmos_entity"}
            if path == "/v1/cosmos/ssi/place":
                try:
                    return 200, self.cosmos.ssi_place_and_levitate(
                        str(body.get("task_id") or f"task_{int(time.time())}"),
                        work_kind=str(body.get("work_kind") or "cpu_batch"),
                        data_locality=str(body.get("data_locality") or "local"),
                        state=body.get("state"),
                        levitate_to=body.get("levitate_to"),
                    )
                except Exception as exc:
                    return 400, {"error": str(exc)}
            if path == "/v1/cosmos/omni/put":
                return 200, self.cosmos.omni.put(
                    str(body.get("key") or "k"),
                    body.get("value"),
                    namespace=str(body.get("namespace") or "global"),
                    tier=str(body.get("tier") or "hot_ram"),
                )
            if path == "/v1/cosmos/omni/sql":
                try:
                    return 200, self.cosmos.omni.sql_query(str(body.get("sql") or ""))
                except Exception as exc:
                    return 400, {"error": str(exc)}
            if path == "/v1/cosmos/omni/heal":
                return 200, self.cosmos.omni.test_gf256_self_heal(int(body.get("seq") or 1))
            if path == "/v1/cosmos/net/resolve":
                try:
                    return 200, self.cosmos.resolve_capability_uri(str(body.get("uri") or ""))
                except Exception as exc:
                    return 400, {"error": str(exc)}
            if path == "/v1/cosmos/immune/ghost-issue":
                return 200, self.cosmos.immune.issue_ghost_token(
                    str(body.get("secret_name") or "API_KEY"),
                    str(body.get("real_value") or ""),
                    list(body.get("allowed_domains") or []),
                )
            if path == "/v1/cosmos/immune/ghost-resolve":
                return 200, self.cosmos.immune.resolve_ghost_token(
                    str(body.get("ghost_token") or ""),
                    str(body.get("target_domain") or ""),
                )
            if path == "/v1/cosmos/autogen/sre":
                return 200, self.cosmos.autogen_sre_cycle(execute=bool(body.get("execute", False)))
            if path == "/v1/cosmos/swarm/spawn":
                try:
                    return 200, self.cosmos.swarm_spawn_agent(
                        str(body.get("agent_id") or "agent1"),
                        str(body.get("target_dir") or "."),
                        max_ram_mb=int(body.get("max_ram_mb") or 512),
                        max_cost_usd=float(body.get("max_cost_usd") or 0.25),
                    )
                except Exception as exc:
                    return 400, {"error": str(exc)}
            if path == "/v1/cosmos/swarm/burn-check":
                return 200, self.cosmos.swarm_check_burn_loop(
                    str(body.get("agent_id") or ""),
                    str(body.get("error_trace") or ""),
                    float(body.get("cost_delta_usd") or 0.0),
                )
            if path == "/v1/cosmos/thermo/flush":
                return 200, self.cosmos.thermo.flush_coalesced()

        # --- v21 CHIMERA-OMEGA ENTITY POST routes ---
        if path.startswith("/v1/omega/"):
            if not self._cartridge_enabled.get("omega_entity", True):
                return 503, {"error": "cartridge_disabled:omega_entity"}
            if path == "/v1/omega/benchmark":
                return 200, self.omega.run_full_entity_benchmark()
            if path == "/v1/omega/intent/compile":
                try:
                    return 200, self.omega.compile_intent(
                        str(body.get("service") or "app"),
                        dict(body.get("invariants") or {}),
                    )
                except (TypeError, ValueError, OverflowError) as exc:
                    return 400, {"ok": False, "error": str(exc)}
            if path == "/v1/omega/akashic/eval":
                return 200, self.omega.akashic_eval(
                    str(body.get("op") or "agg"),
                    list(body.get("records") or []),
                    threshold=float(body.get("threshold") or 0.0),
                )
            if path == "/v1/omega/alchemy/run":
                return 200, self.omega.silicon_alchemy_run(
                    n=int(body.get("n") or 8192),
                    prefer_gpu=bool(body.get("prefer_gpu", True)),
                )
            if path == "/v1/omega/vampire/dispatch":
                raw = str(body.get("payload") or "chimera_vampire_payload").encode("utf-8")
                return 200, self.omega.vampire_cloud_dispatch(raw, scalar=int(body.get("scalar") or 7))
            if path == "/v1/omega/multiverse/race":
                try:
                    return 200, self.omega.multiverse_race(
                        str(body.get("target_dir") or ""),
                        list(body.get("candidates") or []),
                        collapse_winner=bool(body.get("collapse_winner", True)),
                    )
                except Exception as exc:
                    return 400, {"error": str(exc)}
            if path == "/v1/omega/multiverse/ctrl-z":
                return 200, self.omega.global_ctrl_z(body.get("snap_id"))
            if path == "/v1/omega/autopoietic/evolve":
                return 200, self.omega.autopoietic_evolve()

        # --- CHIMERA-BIOS Open Ecosystem Soul POST routes (100% lazy-loaded, Law 1-7 compliant) ---
        if path.startswith("/v1/bios/"):
            if not self._cartridge_enabled.get("bios", True):
                return 503, {"error": "cartridge_disabled:bios"}
            try:
                if path == "/v1/bios/hormones":
                    sec = body.get("secrete") if isinstance(body.get("secrete"), dict) else None
                    return 200, self.bios.hormones(
                        secrete=sec,
                        action=body.get("action"),
                        payload=body,
                    )
                if path == "/v1/bios/pulse":
                    obs_d = body.get("obs") if isinstance(body.get("obs"), dict) else None
                    return 200, self.bios.pulse(obs=obs_d, context=body.get("context"))
                if path == "/v1/bios/predict":
                    obs_d = body.get("obs") if isinstance(body.get("obs"), dict) else None
                    return 200, self.bios.predict(
                        obs=obs_d,
                        context=str(body.get("context") or "general"),
                        horizon_s=float(body.get("horizon_s") or 60.0),
                        action=str(body.get("action") or "all"),
                    )
                if path == "/v1/bios/autophagy":
                    return 200, self.bios.autophagy_dispatch(
                        action=str(body.get("action") or "status"),
                        payload=body,
                    )
                if path == "/v1/bios/parasite/run":
                    return 200, self.bios.parasite_run(
                        rounds=int(body.get("rounds") or 4),
                        seed=body.get("seed"),
                        scenarios=(list(body["scenarios"]) if isinstance(body.get("scenarios"), list) else None),
                    )
                if path == "/v1/bios/ganglia/reconcile":
                    return 200, self.bios.ganglia_reconcile(
                        local_events=(list(body["local_events"]) if isinstance(body.get("local_events"), list) else None),
                        peer_events=(list(body["peer_events"]) if isinstance(body.get("peer_events"), list) else []),
                    )
                if path == "/v1/bios/pheromone":
                    act_p = str(body.get("action") or "").strip().lower()
                    alarm_d = body.get("alarm") if isinstance(body.get("alarm"), dict) else None
                    if alarm_d is None and (act_p == "alarm" or body.get("signal_kind")):
                        alarm_d = {
                            "rel_path": body.get("rel_path") or body.get("path") or ".",
                            "signal_kind": body.get("signal_kind") or "regression",
                            "severity": body.get("severity", 0.6),
                            "reason": body.get("reason") or "",
                            "agent_id": body.get("agent_id") or "ecosystem",
                        }
                    coedits_l = body.get("coedits") if isinstance(body.get("coedits"), list) else None
                    if coedits_l is None and isinstance(body.get("files"), list):
                        coedits_l = body["files"]
                    meth_d = body.get("methylation") if isinstance(body.get("methylation"), dict) else None
                    if meth_d is None and (act_p == "methylate" or body.get("gene_policy")):
                        meth_d = {
                            "locus": body.get("locus") or body.get("rel_path") or body.get("path") or ".",
                            "gene_policy": body.get("gene_policy") or "extra_verify",
                            "strength": body.get("strength", 0.8),
                            "half_life_days": body.get("half_life_days", 7.0),
                            "reason": body.get("reason") or "",
                        }
                    return 200, self.bios.pheromone(
                        repo=str(body.get("repo") or "."),
                        rel_path=str(body.get("rel_path") or body.get("path") or ""),
                        action=act_p or None,
                        alarm=alarm_d,
                        coedits=coedits_l,
                        methylation=meth_d,
                        max_tokens=int(body.get("max_tokens") or 40),
                    )
                if path == "/v1/bios/umwelt":
                    sig = body.get("signal") if isinstance(body.get("signal"), dict) else None
                    if sig is None and body.get("event_kind"):
                        sig = body
                    act_u = str(body.get("action") or ("assess" if sig is not None else "status"))
                    return 200, self.bios.umwelt_dispatch(
                        signal=sig,
                        action=act_u,
                        lead_minutes=float(body.get("lead_minutes") or 5.0),
                    )
                if path == "/v1/bios/hgt":
                    return 200, self.bios.hgt_dispatch(
                        action=str(body.get("action") or "list"),
                        payload=body,
                    )
                if path == "/v1/bios/spore/attach":
                    return 200, self.bios.spore_attach(body)
                if path == "/v1/bios/spore/autotomy":
                    sid = str(body.get("spore_id") or "").strip()
                    if not sid:
                        return 400, {"ok": False, "error": "missing_spore_id"}
                    return 200, self.bios.spore_autotomy(sid, reason=str(body.get("reason") or "detach"))
                if path == "/v1/bios/spore/seed":
                    return 200, self.bios.spore_seed(body)
                if path == "/v1/bios/soul/scar":
                    return 200, self.bios.soul_record_scar(body)
                if path == "/v1/bios/sync":
                    blend_val = float(body.get("blend") if body.get("blend") is not None else 0.35)
                    # Mode 1: Inbound peer sync carrying an explicit sync bundle
                    if isinstance(body.get("bundle"), dict):
                        if client_ip not in ("127.0.0.1", "::1", "localhost"):
                            presented_auth = headers.get("X-Chimera-Peer-Auth") if headers else None
                            if presented_auth is not None:
                                from .peer_guard import verify_peer_auth

                                if not verify_peer_auth(presented_auth):
                                    return 403, {"ok": False, "error": "peer_auth_required"}
                        bidir = bool(body.get("bidirectional", False))
                        res_in = self.bios.apply_sync_bundle(
                            body["bundle"],
                            blend=blend_val,
                            return_reply_bundle=bidir,
                        )
                        try:
                            self.daemon.record_flow(
                                "phantom",
                                str(res_in.get("peer_node") or "peer"),
                                str(self.daemon.config.node_name),
                                "BIOS_SYNC_IN",
                                wire_bytes=len(raw_body),
                                elapsed_ms=float(res_in.get("elapsed_ms") or 0.0),
                                detail=f"merkle={str(res_in.get('merkle_root') or '')[:12]} scars+={res_in.get('scars_imported', 0)}",
                                ok=True,
                            )
                        except Exception:
                            pass
                        return 200, res_in

                    # Mode 2: Active 2-way bidirectional sync trigger (PHANTOM-5MS first, HTTP peer fallback)
                    explicit_peer = str(body.get("peer_url") or body.get("peer_base") or "").strip().rstrip("/")
                    timeout_s = max(0.5, min(15.0, float(body.get("timeout_s") or body.get("timeout") or 4.0)))
                    self_base = self.anchor_url.rstrip("/")
                    direct_base = ""
                    try:
                        direct_base = str(self.daemon.peer_http_base() or "").strip().rstrip("/")
                    except Exception:
                        direct_base = ""

                    candidates: list[tuple[str, str]] = []
                    if explicit_peer:
                        candidates.append((explicit_peer, "explicit"))
                    else:
                        try:
                            act_base = str(self.daemon.active_edge_peer_base() or "").strip().rstrip("/")
                        except Exception:
                            act_base = ""
                        if act_base and act_base != self_base:
                            t_kind = "phantom_5ms" if (direct_base and act_base != direct_base) else "direct_http"
                            candidates.append((act_base, t_kind))
                        if (
                            direct_base
                            and direct_base != self_base
                            and getattr(self.daemon.config, "peer_ipv4", "")
                            and all(c[0] != direct_base for c in candidates)
                        ):
                            candidates.append((direct_base, "direct_http"))

                    if not candidates:
                        return 503, {
                            "ok": False,
                            "error": "no_peer_configured",
                            "node_name": str(self.daemon.config.node_name),
                            "merkle_converged": False,
                            "auto_activated": False,
                        }

                    last_res: dict[str, Any] = {"ok": False, "error": "peer_sync_failed"}
                    tried: list[str] = []
                    for cand_url, transport_kind in candidates:
                        tried.append(cand_url)
                        res_sync = self.bios.sync_with_peer(
                            cand_url,
                            blend=blend_val,
                            timeout_s=timeout_s,
                            request_authorizer=self.daemon.authenticate_peer_request,
                        )
                        if res_sync.get("ok"):
                            res_sync["transport"] = transport_kind
                            try:
                                self.daemon.record_flow(
                                    "phantom",
                                    str(self.daemon.config.node_name),
                                    str(res_sync.get("peer_node") or self.daemon.config.peer_name or "peer"),
                                    "BIOS_SYNC_2WAY",
                                    wire_bytes=12,
                                    elapsed_ms=float(res_sync.get("rtt_ms") or 0.0),
                                    detail=f"via={transport_kind} converged={res_sync.get('merkle_converged')}",
                                    ok=True,
                                )
                            except Exception:
                                pass
                            return 200, res_sync
                        last_res = res_sync
                    last_res["tried_urls"] = tried
                    return 502, last_res
            except KeyError as exc:
                return 404, {"ok": False, "error": str(exc)}
            except (TypeError, ValueError) as exc:
                return 400, {"ok": False, "error": str(exc)}

        return None

    def handle_host_proxy(
        self,
        method: str,
        raw_path: str,
        headers: Any,
        raw_body: bytes = b"",
        *,
        response_writer: Callable[[Any], None] | None = None,
    ) -> tuple[int, str, bytes] | Literal[True] | None:
        """A tuple for buffered callers, True after streaming, None for non-virtual hosts."""
        host_hdr = str(headers.get("Host") or "").strip().lower()
        hostname = host_hdr.split(":", 1)[0]
        if not hostname.endswith(".chimera.local"):
            return None
        from urllib.parse import urlsplit

        if urlsplit(raw_path).path in _OPERATOR_ONLY_PATHS:
            return 403, "application/json", b'{"ok":false,"error":"virtual_host_denied"}'
        app_sub = hostname[: -len(".chimera.local")].strip(".")
        if not app_sub:
            return None
        def find_target(apps):
            return next((a for a in apps if a.get("app") == app_sub or a.get("domain") == hostname), None)

        hop_header = "X-Chimera-Vhost-Hop"
        from_peer = any(name.lower() == hop_header.lower() for name in headers)
        can_forward = not from_peer and not self.ephemeral and bool(self.daemon.config.peer_ipv4)
        local = find_target(self.registry.list_apps())
        port = int((local or {}).get("port") or 0)
        if not port and not (can_forward and find_target(self.merged_apps())):
            return 404, "application/json", json.dumps({"error": f"unknown_chimera_domain:{hostname}"}).encode("utf-8")

        import http.client
        import urllib.error
        import urllib.request

        opener = direct_opener()
        fwd_headers = {
            k: v for k, v in headers.items()
            if k.lower() not in ("host", "connection", "content-length", "transfer-encoding",
                                 "x-chimera-peer-auth", "x-chimera-vhost-hop")
        }
        fwd_headers["X-Forwarded-Host"] = host_hdr
        attempts: list[tuple[str, dict[str, str]]] = []
        if port:
            attempts.append((f"http://127.0.0.1:{port}{raw_path}", fwd_headers))
        if can_forward:
            try:
                pbase = self.daemon.active_edge_peer_base().rstrip("/")
            except (OSError, ValueError, RuntimeError):
                pbase = ""
            if pbase:
                attempts.append((f"{pbase}{raw_path}", {**fwd_headers, "Host": hostname, hop_header: "1"}))

        last_err = ""
        for url, hdrs in attempts:
            try:
                req = urllib.request.Request(
                    url,
                    data=raw_body if method in ("POST", "PUT", "PATCH") else None,
                    headers=hdrs,
                    method=method,
                )
                response = opener.open(req, timeout=8.0)
            except urllib.error.HTTPError as exc:
                response = exc
            except (OSError, http.client.HTTPException, ValueError) as exc:
                last_err = str(exc)
                # A write may be retried on a peer only after a refusal to
                # connect. The local app may already have processed it otherwise.
                if method not in ("GET", "HEAD") and not isinstance(getattr(exc, "reason", exc), ConnectionRefusedError):
                    break
                continue
            # Do not retry an upstream operation once a reply has been handed
            # to a downstream connection, even on a broken pipe partway through.
            with response as stream:
                if response_writer is not None:
                    response_writer(stream)
                    return True
                ct = stream.headers.get("Content-Type", "application/octet-stream") if stream.headers else "application/json"
                return stream.status, ct, stream.read()
        return 502, "application/json", json.dumps({"error": f"chimera_local_proxy_failed:{hostname}:{last_err}"}).encode("utf-8")

    def _resolve_peer_egress_proxy(self) -> str | None:
        if self.ephemeral:
            return None
        env_url = os.environ.get("CHIMERA_PEER_EGRESS_URL", "").strip()
        if env_url and (
            self._is_loopback_http_url(env_url)
            or os.environ.get("CHIMERA_ALLOW_REMOTE_EGRESS_URL") == "1"
        ):
            return env_url
        cfg_url = str(getattr(self.daemon.config, "peer_egress_proxy_url", "") or "").strip()
        if cfg_url and (
            self._is_loopback_http_url(cfg_url)
            or os.environ.get("CHIMERA_ALLOW_REMOTE_EGRESS_URL") == "1"
        ):
            return cfg_url

        # Auto-discover encrypted PHANTOM-5MS loopback forward -> peer's 127.0.0.1:9781
        try:
            ph_health = self.daemon.get_cached_peer_health() if hasattr(self.daemon, "get_cached_peer_health") else None
            if isinstance(ph_health, dict) and ph_health.get("online") is False:
                return None
            if isinstance(ph_health, dict):
                zw = ph_health.get("zero_weight")
                if isinstance(zw, dict) and zw.get("zero_weight_ok") is False:
                    return None
        except Exception:
            pass

        ph_cli = getattr(self.daemon, "_phantom_client", None)
        if ph_cli is not None:
            try:
                st = ph_cli.status()
                if st.get("connected"):
                    listeners = st.get("listeners") or {}
                    # PhantomTunnelClient.status()["listeners"] maps remote_port -> local_port (e.g. {"9781": 9791})
                    lport = listeners.get(9781) or listeners.get("9781")
                    if lport and int(lport) > 0:
                        return f"http://127.0.0.1:{int(lport)}"
                    for k, v in (st.get("forwards") or {}).items():
                        if int(v) == 9781 and int(k) > 0:
                            return f"http://127.0.0.1:{int(k)}"
            except Exception:
                pass

        ph_srv = getattr(self.daemon, "_phantom_srv", None)
        if ph_srv is not None:
            try:
                st = ph_srv.stats()
                if st.get("sessions") or st.get("active_sessions", 0) > 0:
                    rev = st.get("reverse_listeners") or {}
                    lport = rev.get(9781) or rev.get("9781")
                    if lport and int(lport) > 0:
                        return f"http://127.0.0.1:{int(lport)}"
                    for k, v in (st.get("reverse_forwards") or {}).items():
                        if int(v) == 9781 and int(k) > 0:
                            return f"http://127.0.0.1:{int(k)}"
            except Exception:
                pass
        return None

    def _ensure_symbiote_engine(self) -> Any:
        sym = getattr(getattr(self.daemon, "overmind", None), "symbiote", None)
        if sym is not None:
            return sym
        with self._engine_lock:
            if self._fallback_symbiote is None:
                from ..symbiote_engine import ChimeraSymbioteEngine

                self._fallback_symbiote = ChimeraSymbioteEngine(ops_dir=Path(self.daemon.ops_dir))
            return self._fallback_symbiote

    @staticmethod
    def _is_loopback_http_url(url: str) -> bool:
        try:
            p = urllib.parse.urlsplit(str(url or "").strip())
            host = (p.hostname or "").lower().strip("[]")
            return p.scheme == "http" and host in ("127.0.0.1", "localhost", "::1") and bool(p.port)
        except Exception:
            return False

    def _discover_openai_gateways(
        self,
        headers: Any,
        *,
        model: str = "",
    ) -> list[tuple[str, dict[str, str]]]:
        """Discover local & peer OpenAI-compatible gateways declaratively (zero vendor hardcoding)."""
        is_hop = str(headers.get("X-Chimera-OpenAI-Hop") or "") == "1"
        gateways: list[tuple[str, dict[str, str]]] = []
        seen: set[str] = set()

        def _add(base_url: str, extra: dict[str, str] | None = None) -> None:
            b = str(base_url or "").strip().rstrip("/")
            if not b or b in seen:
                return
            seen.add(b)
            gateways.append((b, dict(extra or {})))

        # 1. Explicit per-request loopback upstream override (strictly loopback-only)
        override = str(headers.get("X-Chimera-Upstream") or "").strip().rstrip("/")
        if override and self._is_loopback_http_url(override):
            _add(override)

        # 2. Cached model -> gateway affinity route
        if model:
            now_m = time.monotonic()
            with self._openai_models_lock:
                cached = self._openai_model_routes.get(model)
            if cached and now_m < float(cached[1]):
                _add(cached[0])

        # 3. Declarative linked/attached apps advertising openai/llm-gateway capability
        try:
            for app in self.registry.list_apps():
                port = int(app.get("port") or 0)
                if port <= 0:
                    continue
                needs = {str(x).lower() for x in (app.get("needs") or [])}
                caps = {str(x).lower() for x in (app.get("capabilities") or [])}
                adapter = app.get("adapter") if isinstance(app.get("adapter"), dict) else {}
                role = str(adapter.get("role") or "").lower()
                if (
                    needs.intersection({"openai", "openai-gateway", "llm-gateway"})
                    or caps.intersection({"openai", "openai-gateway", "llm-gateway"})
                    or role == "openai_gateway"
                ):
                    _add(f"http://127.0.0.1:{port}")
        except Exception:
            pass

        # 4. Configured default local relay (e.g. tquota :12500)
        relay_base = str(getattr(self.daemon.config, "tquota_relay_url", "") or "http://127.0.0.1:12500").rstrip("/")
        if relay_base:
            _add(relay_base)

        # 5. Cross-host peer fallback (anti-loop protected)
        if (not is_hop) and (not self.ephemeral) and getattr(self.daemon.config, "peer_ipv4", ""):
            try:
                pbase = (self.daemon.active_edge_peer_base() or "").rstrip("/")
                if pbase:
                    _add(f"{pbase}/v1/openai", {"X-Chimera-OpenAI-Hop": "1"})
            except Exception:
                pass

        return gateways

    def openai_conduit_stats(self) -> dict[str, Any]:
        with self._openai_conduit_lock:
            st = dict(self._openai_conduit_stats)
            st["turns_in_ledger"] = len(self._turn_ledger)
        chunks_in = int(st.get("sse_chunks_in") or 0)
        flushes_out = max(1, int(st.get("sse_flushes_out") or 0))
        st["coalesce_ratio"] = round(chunks_in / flushes_out, 2) if chunks_in else 1.0
        with self._openai_models_lock:
            st["cached_model_routes"] = {k: v[0] for k, v in self._openai_model_routes.items()}
        st["gateways"] = [b for b, _ in self._discover_openai_gateways({})]
        st["precog"] = self._precog_pool.stats()
        st["peer_egress_proxy"] = self._resolve_peer_egress_proxy() or ""
        return st

    @staticmethod
    def _sanitize_turn_id(raw: str | None) -> str:
        s = str(raw or "").strip()
        if s and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", s):
            return s
        return f"turn-{hashlib.blake2s(f'{time.time_ns()}-{threading.get_ident()}'.encode('ascii'), digest_size=6).hexdigest()}"

    @staticmethod
    def _hash_prompt_items(items: list[Any]) -> tuple[list[str], list[dict[str, Any]]]:
        """Single-pass item digest + compact hash-only metadata (0 raw text retained)."""
        digests: list[str] = []
        metas: list[dict[str, Any]] = []
        for idx, item in enumerate(items):
            encoded = json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
                "utf-8", errors="ignore"
            )
            digests.append(hashlib.blake2s(encoded, digest_size=8).hexdigest())
            if idx < 256:
                if isinstance(item, dict):
                    fhashes: dict[str, str] = {}
                    for fk in list(item.keys())[:16]:
                        fv = json.dumps(item[fk], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
                            "utf-8", errors="ignore"
                        )
                        fhashes[str(fk)[:32]] = hashlib.blake2s(fv, digest_size=8).hexdigest()
                    metas.append(
                        {
                            "role": str(item.get("role") or item.get("type") or "")[:32],
                            "est_tokens": max(1, len(encoded) // 4),
                            "field_hashes": fhashes,
                        }
                    )
                else:
                    metas.append({"role": "", "est_tokens": max(1, len(encoded) // 4), "field_hashes": {}})
        return digests, metas

    def _record_turn_state(self, turn_id: str, updates: dict[str, Any]) -> None:
        with self._openai_conduit_lock:
            row = self._turn_ledger.get(turn_id)
            if row is None:
                row = {"turn_id": turn_id}
                self._turn_ledger[turn_id] = row
                self._openai_conduit_stats["turns_tracked"] += 1
            row.update(updates)
            self._turn_ledger.move_to_end(turn_id)
            while len(self._turn_ledger) > 64:
                self._turn_ledger.popitem(last=False)

    def handle_openai_post_stream(
        self,
        handler: Any,
        parsed: Any,
        raw_body: bytes,
        headers: Any,
    ) -> bool:
        """Zero-IQ-Loss SSE Streaming Conduit with 16ms Frame Coalescer, Detached Immortal Harvest & Merkle Prefix Audit."""
        import queue as _queue

        sub_ep = parsed.path[len("/v1/openai") :]
        if parsed.query:
            sub_ep = f"{sub_ep}?{parsed.query}"

        try:
            body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            if not isinstance(body, dict):
                body = {}
        except Exception:
            err_b = json.dumps({"error": "invalid_json_body"}).encode("utf-8")
            handler.send_response(400)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(err_b)))
            handler.end_headers()
            handler.wfile.write(err_b)
            return True

        with self._openai_conduit_lock:
            self._openai_conduit_stats["requests_total"] += 1

        model = str(body.get("model") or "")
        is_stream = bool(body.get("stream", False))
        no_replay = str(headers.get("X-Chimera-No-Replay") or "").strip() in ("1", "true", "yes")
        precog_enabled = str(headers.get("X-Chimera-Precog") or "1").strip() not in ("0", "false", "no")
        precog_exec = str(headers.get("X-Chimera-Precog-Exec") or "").strip() in ("1", "true", "yes")
        workspace_root = str(headers.get("X-Chimera-Workspace") or "").strip()
        turn_id = self._sanitize_turn_id(headers.get("X-Chimera-Turn-Id"))
        try:
            coalesce_ms = max(0, min(100, int(headers.get("X-Chimera-Coalesce-Ms") or 16)))
        except (TypeError, ValueError):
            coalesce_ms = 16
        coalesce_s = coalesce_ms / 1000.0

        # 1. O(log N) Deterministic Merkle Prefix-Cache Audit + Hash-Only Forensics (zero prompt mutation!)
        symbiote = self._ensure_symbiote_engine()
        prefix_clean = True
        prefix_root = ""
        sticky_key = ""
        session_id = str(headers.get("X-Chimera-Session") or "").strip()
        forensic_diff: dict[str, Any] = {}
        turn_key = ""
        items = body.get("messages") if isinstance(body.get("messages"), list) else (
            body.get("input") if isinstance(body.get("input"), list) else []
        )
        # S5/S7 Smart Default-On Token-Quota Shield (instant kill-switch: X-Chimera-Verbatim: 1 or per-feature =0)
        verbatim_req = str(headers.get("X-Chimera-Verbatim") or "").strip().lower() in ("1", "true", "yes")
        tokens_saved_turn = 0
        quota_posture = "GREEN"
        try:
            os_rt = getattr(self.daemon, "omega_spine", None)
            if os_rt is not None and hasattr(os_rt, "quota_shield"):
                quota_posture = str(os_rt.quota_shield.status().get("posture") or "GREEN").upper()
        except Exception:
            quota_posture = "GREEN"

        swarm_converge = (not verbatim_req) and (
            str(headers.get("X-Chimera-Swarm-Converge") or os.environ.get("CHIMERA_SWARM_KV_CONVERGE", "1")).strip().lower()
            not in ("0", "false", "no", "off")
        )
        if swarm_converge and isinstance(body.get("messages"), list) and body["messages"]:
            try:
                from .swarm_concurrency import get_swarm_concurrency_hub
                from .tquota_outer_ring import get_tquota_outer_hub
                sgroup = str(headers.get("X-Chimera-Swarm-Group") or workspace_root or "default")
                cv = get_swarm_concurrency_hub().kv_converger.converge(body["messages"], swarm_group=sgroup)
                if cv.get("ok") and cv.get("demoted_lines", 0) > 0:
                    body["messages"] = cv["messages"]
                    items = cv["messages"]
                    raw_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
                    if cv.get("sticky_key"):
                        sticky_key = str(cv["sticky_key"])
                if cv.get("kv_cache_hit"):
                    kv_saved = int(cv.get("prefix_tokens_est") or 0)
                    tokens_saved_turn += kv_saved
                    get_tquota_outer_hub().record_savings(kv_prefix_tokens=kv_saved)
            except Exception:
                pass

        # S7 Smart Default-On Stale Tool-Output Diet + Lossless Duplicate Collapse (0-op when no stale >threshold blobs)
        tquota_diet_on = (not verbatim_req) and (
            str(headers.get("X-Chimera-Tquota-Diet") or os.environ.get("CHIMERA_TQUOTA_DIET", "1")).strip().lower()
            not in ("0", "false", "no", "off")
        )
        if tquota_diet_on and isinstance(body.get("messages"), list) and len(body["messages"]) > 3:
            try:
                from .tquota_outer_ring import get_tquota_outer_hub
                tq_hub = get_tquota_outer_hub()
                dr = tq_hub.diet.compact_messages(body["messages"], quota_posture=quota_posture)
                if dr.get("compacted_count", 0) > 0 or dr.get("duplicates_collapsed", 0) > 0:
                    body["messages"] = dr["messages"]
                    items = dr["messages"]
                    raw_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
                    est_tok = int(dr.get("est_tokens_saved") or 0)
                    tokens_saved_turn += est_tok
                    tq_hub.record_savings(
                        diet_tokens=est_tok if dr.get("compacted_count", 0) > 0 else 0,
                        dedup_tokens=est_tok if (dr.get("duplicates_collapsed", 0) > 0 and dr.get("compacted_count", 0) == 0) else 0,
                    )
            except Exception:
                pass

        # S7 Tool-Schema Slimmer (auto-activates on RED 5h quota posture or X-Chimera-Slim-Tools: 1)
        slim_hdr = str(headers.get("X-Chimera-Slim-Tools") or os.environ.get("CHIMERA_TQUOTA_SLIM_TOOLS", "auto")).strip().lower()
        slim_on = (not verbatim_req) and (slim_hdr in ("1", "true", "yes") or (slim_hdr == "auto" and quota_posture == "RED"))
        if slim_on and isinstance(body.get("tools"), list) and body["tools"]:
            try:
                from .tquota_outer_ring import get_tquota_outer_hub, slim_tool_definitions
                slimmed, saved_b = slim_tool_definitions(body["tools"])
                if saved_b > 0:
                    body["tools"] = slimmed
                    raw_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
                    tokens_saved_turn += saved_b // 4
                    get_tquota_outer_hub().record_savings(tool_slim_tokens=saved_b // 4)
            except Exception:
                pass

        # S7 Smart Default-On Deterministic Micro-Call Memo (temperature <= 0.1, non-stream, skipped on no_replay)
        tquota_memo_on = (not verbatim_req) and (not no_replay) and (
            str(headers.get("X-Chimera-Tquota-Memo") or os.environ.get("CHIMERA_TQUOTA_MEMO", "1")).strip().lower()
            not in ("0", "false", "no", "off")
        )
        if tquota_memo_on and not is_stream:
            try:
                from .tquota_outer_ring import get_tquota_outer_hub
                tq_hub = get_tquota_outer_hub()
                mhit = tq_hub.memo.get(body)
                if mhit is not None:
                    est_m = max(32, len(raw_body) // 4)
                    tq_hub.record_savings(memo_tokens=est_m, calls_avoided=1)
                    mb = json.dumps(mhit, ensure_ascii=False).encode("utf-8")
                    handler.send_response(200)
                    handler.send_header("Content-Type", "application/json")
                    handler.send_header("Content-Length", str(len(mb)))
                    handler.send_header("X-Chimera-Conduit", "tquota-micro-memo")
                    handler.send_header("X-Chimera-Micro-Memo", "HIT")
                    handler.send_header("X-Chimera-Tokens-Saved", str(est_m))
                    handler.send_header("Connection", "close")
                    handler.end_headers()
                    handler.wfile.write(mb)
                    handler.wfile.flush()
                    return True
            except Exception:
                pass

        # S7 Swarm 429 Token-Bucket Pacer (0 ms for normal bursts <=6; smooths 8-16 agent thundering herds)
        tquota_pace_on = (not verbatim_req) and (
            str(headers.get("X-Chimera-Tquota-Pace") or os.environ.get("CHIMERA_TQUOTA_PACE", "1")).strip().lower()
            not in ("0", "false", "no", "off")
        )
        if tquota_pace_on:
            try:
                from .tquota_outer_ring import get_tquota_outer_hub
                pcr = get_tquota_outer_hub().pacer
                pcr.acquire_slot(max_wait_s=2.0)
                pcr.release_slot()
            except Exception:
                pass
        if items and symbiote is not None:
            try:
                digests, item_metas = self._hash_prompt_items(items)
                if not session_id:
                    session_id = digests[0] if digests else "default"
                audit = symbiote.audit_prefix(session_id, digests, item_metas=item_metas)
                prefix_clean = not bool(audit.get("mid_prefix_break", False))
                prefix_root = str(audit.get("prefix_root") or "")
                sticky_key = str(audit.get("sticky_key") or audit.get("matched_prefix_root") or (digests[0] if digests else prefix_root))
                forensic_diff = audit.get("forensic_diff") if isinstance(audit.get("forensic_diff"), dict) else {}
                lost_tok = int(forensic_diff.get("lost_tokens_est") or 0) if not prefix_clean else 0
                with self._openai_conduit_lock:
                    self._openai_conduit_stats["prefix_audits"] += 1
                    if not prefix_clean:
                        self._openai_conduit_stats["prefix_breaks"] += 1
                        self._openai_conduit_stats["prefix_tokens_lost_est"] += lost_tok
                if not prefix_clean:
                    ev_payload = {
                        "turn_id": turn_id,
                        "session_id": session_id,
                        "model": model,
                        "break_index": audit.get("break_index"),
                        "item_count": len(digests),
                        **forensic_diff,
                    }
                    try:
                        self.blackbox.record_forensic("kv_prefix_break", ev_payload)
                    except Exception:
                        pass
                    try:
                        self.pulse.publish("llm.prefix_break", ev_payload, app="hydra-conduit", relay=False)
                    except Exception:
                        pass
                turn_key = hashlib.blake2s(
                    f"{sub_ep}\n{model}\n{prefix_root}\n{digests[-1] if digests else ''}".encode("utf-8"),
                    digest_size=16,
                ).hexdigest()
            except Exception:
                pass
        elif symbiote is not None:
            turn_key = hashlib.blake2s(raw_body or b"{}", digest_size=16).hexdigest()

        self._record_turn_state(
            turn_id,
            {
                "session_id": session_id or "default",
                "model": model,
                "prefix_root": prefix_root,
                "sticky_key": sticky_key,
                "prefix_clean": prefix_clean,
                "turn_key": turn_key,
                "workspace_root": workspace_root,
                "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "status": "inflight",
            },
        )
        try:
            self.pulse.publish(
                "llm.turn_start",
                {"turn_id": turn_id, "session_id": session_id or "default", "model": model, "prefix_clean": prefix_clean},
                app="hydra-conduit",
                relay=False,
            )
        except Exception:
            pass

        # 2. Immortal Harvest Replay (ONLY for previously detached aborted turns!)
        if is_stream and (not no_replay) and turn_key and symbiote is not None:
            try:
                hit = symbiote.lookup_immortal(turn_key, require_detached=True, include_bytes=True)
                if hit.get("found") and hit.get("status") == "completed" and hit.get("sse_b64"):
                    sse_bytes = base64.b64decode(hit["sse_b64"])
                    try:
                        handler.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError:
                        pass
                    handler.send_response(200)
                    handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    handler.send_header("Cache-Control", "no-cache")
                    handler.send_header("Transfer-Encoding", "chunked")
                    handler.send_header("Connection", "close")
                    handler.send_header("X-Chimera-Conduit", "hydra-sse")
                    handler.send_header("X-Chimera-Immortal", "HIT")
                    handler.send_header("X-Chimera-Turn-Id", turn_id)
                    handler.send_header("X-Chimera-Prefix-Clean", "1" if prefix_clean else "0")
                    if prefix_root:
                        handler.send_header("X-Chimera-Prefix-Root", prefix_root)
                    if sticky_key:
                        handler.send_header("X-Chimera-Prefix-Sticky", sticky_key)
                    handler.end_headers()
                    for off in range(0, len(sse_bytes), 16384):
                        part = sse_bytes[off : off + 16384]
                        handler.wfile.write(f"{len(part):x}\r\n".encode("ascii") + part + b"\r\n")
                    handler.wfile.write(b"0\r\n\r\n")
                    handler.wfile.flush()
                    # Consume detached entry once replayed so later intentional re-runs hit upstream fresh
                    with symbiote._lock:
                        symbiote._immortal.pop(turn_key, None)
                    with self._openai_conduit_lock:
                        self._openai_conduit_stats["streams_total"] += 1
                        self._openai_conduit_stats["immortal_replays"] += 1
                        self._openai_conduit_stats["bytes_streamed"] += len(sse_bytes)
                    self._record_turn_state(
                        turn_id,
                        {"status": "replayed", "bytes_streamed": len(sse_bytes), "ended_at": datetime.now().astimezone().isoformat(timespec="seconds")},
                    )
                    return True
            except Exception:
                pass

        # 3. Forward raw_body verbatim (or via Universal Protocol Shim + Self-Healing Conduit Shield)
        from .ct_scanner import anthropic_to_openai_response, classify_http_fault, openai_to_anthropic_request

        t_req_start = time.perf_counter()
        self_heal = str(headers.get("X-Chimera-Self-Heal") or "1").strip() not in ("0", "false", "no")
        dna_entry = self._dna.get(model) if model else None
        upstream_proto = str(
            headers.get("X-Chimera-Upstream-Protocol")
            or (dna_entry.get("protocol") if isinstance(dna_entry, dict) else "")
            or "openai"
        ).strip().lower()

        gateways = self._discover_openai_gateways(headers, model=model)
        fwd_headers: dict[str, str] = {
            "Content-Type": str(headers.get("Content-Type") or "application/json"),
            "Content-Length": str(len(raw_body)),
            "Accept": str(headers.get("Accept") or ("text/event-stream" if is_stream else "application/json")),
            "Connection": "close",
            "X-Chimera-Turn-Id": turn_id,
            "X-Chimera-Prefix-Clean": "1" if prefix_clean else "0",
        }
        if prefix_root:
            fwd_headers["X-Chimera-Prefix-Root"] = prefix_root
        if sticky_key:
            fwd_headers["X-Chimera-Prefix-Sticky"] = sticky_key
        for passthru in ("Authorization", "OpenAI-Organization", "OpenAI-Beta", "X-Api-Key"):
            val = headers.get(passthru)
            if val:
                fwd_headers[passthru] = str(val)

        send_body = raw_body
        proto_shimmed = False
        if upstream_proto == "anthropic" and "/chat/completions" in sub_ep:
            anth_obj = openai_to_anthropic_request(body)
            anth_obj.pop("stream", None)
            send_body = json.dumps(anth_obj, ensure_ascii=False).encode("utf-8")
            fwd_headers["Content-Length"] = str(len(send_body))
            fwd_headers["Accept"] = "application/json"
            fwd_headers.setdefault("anthropic-version", "2023-06-01")
            if "X-Api-Key" in fwd_headers and "x-api-key" not in fwd_headers:
                fwd_headers["x-api-key"] = fwd_headers["X-Api-Key"]
            proto_shimmed = True

        conn: http.client.HTTPConnection | None = None
        resp: http.client.HTTPResponse | None = None
        chosen_base = ""
        self_healed_tag = ""
        last_err = "no_gateways"
        for gw_idx, (base_url, extra_hdrs) in enumerate(gateways):
            u = urllib.parse.urlsplit(base_url)
            u_host = u.hostname or "127.0.0.1"
            u_port = int(u.port or (443 if u.scheme == "https" else 80))
            u_prefix = u.path.rstrip("/")
            target_path = f"{u_prefix}/v1/messages" if proto_shimmed else f"{u_prefix}{sub_ep}"
            c_try: http.client.HTTPConnection | None = None
            try:
                if u.scheme == "https":
                    c_try = http.client.HTTPSConnection(u_host, u_port, timeout=300.0)
                else:
                    c_try = http.client.HTTPConnection(u_host, u_port, timeout=300.0)
                c_try.connect()
                if c_try.sock is not None:
                    try:
                        c_try.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError:
                        pass
                req_hdrs = {**fwd_headers, **extra_hdrs}
                c_try.request("POST", target_path, body=send_body, headers=req_hdrs)
                r_try = c_try.getresponse()

                # Self-Heal #1: Automatic failover across gateways on 502/503 maintenance
                if self_heal and r_try.status in (502, 503) and gw_idx < len(gateways) - 1:
                    _err_preview = r_try.read(512).decode("utf-8", errors="ignore")
                    c_try.close()
                    if model:
                        self._dna.record_runtime_outcome(model, ok=False, fault_class=classify_http_fault(r_try.status, _err_preview))
                    self_healed_tag = "gateway_failover"
                    last_err = f"{base_url}: HTTP {r_try.status}"
                    continue

                # Self-Heal #2: On HTTP 400 retry_blocked, jitter temperature -0.04 and retry once!
                if self_heal and r_try.status == 400 and (not proto_shimmed):
                    err_bytes = r_try.read()
                    err_txt = err_bytes.decode("utf-8", errors="ignore")
                    if classify_http_fault(400, err_txt) == "retry_blocked":
                        c_try.close()
                        if model:
                            self._dna.record_runtime_outcome(model, ok=False, fault_class="retry_blocked")
                        try:
                            j_retry = dict(body)
                            cur_t = float(j_retry.get("temperature") if j_retry.get("temperature") is not None else 0.7)
                            j_retry["temperature"] = round(max(0.05, cur_t - 0.04), 3)
                            rb_jitter = json.dumps(j_retry, ensure_ascii=False).encode("utf-8")
                            c_try = (
                                http.client.HTTPSConnection(u_host, u_port, timeout=300.0)
                                if u.scheme == "https"
                                else http.client.HTTPConnection(u_host, u_port, timeout=300.0)
                            )
                            c_try.connect()
                            if c_try.sock is not None:
                                try:
                                    c_try.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                                except OSError:
                                    pass
                            j_hdrs = {**req_hdrs, "Content-Length": str(len(rb_jitter))}
                            c_try.request("POST", target_path, body=rb_jitter, headers=j_hdrs)
                            r_try = c_try.getresponse()
                            self_healed_tag = "retry_jitter"
                        except Exception:
                            raise
                    else:
                        # Replay exact 400 error body back to client cleanly
                        c_try.close()
                        handler.send_response(400)
                        handler.send_header("Content-Type", str(r_try.getheader("Content-Type") or "application/json"))
                        handler.send_header("Content-Length", str(len(err_bytes)))
                        handler.send_header("X-Chimera-Conduit", "hydra-json")
                        handler.send_header("X-Chimera-Upstream", base_url)
                        handler.send_header("X-Chimera-Turn-Id", turn_id)
                        handler.send_header("Connection", "close")
                        handler.end_headers()
                        handler.wfile.write(err_bytes)
                        handler.wfile.flush()
                        if model:
                            self._dna.record_runtime_outcome(model, ok=False, fault_class=classify_http_fault(400, err_txt))
                        return True

                resp = r_try
                conn = c_try
                chosen_base = base_url
                break
            except Exception as exc:
                last_err = f"{base_url}: {exc}"
                if c_try is not None:
                    try:
                        c_try.close()
                    except Exception:
                        pass

        if conn is None or resp is None:
            err_b = json.dumps(
                {
                    "error": f"openai_relay_unavailable:{last_err}",
                    "hint": "Ensure a local OpenAI gateway is linked (needs=['openai']) or tquota (:12500) is active.",
                }
            ).encode("utf-8")
            handler.send_response(503)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(err_b)))
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.wfile.write(err_b)
            return True

        ctype = str(resp.getheader("Content-Type") or "application/json")
        is_sse_resp = resp.status == 200 and ("text/event-stream" in ctype.lower())

        # Non-SSE response (JSON completion or upstream 4xx/5xx error): pass through cleanly
        if not is_sse_resp:
            try:
                body_out = resp.read()
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
            fault_detected = classify_http_fault(resp.status, body_out.decode("utf-8", errors="ignore"))
            if resp.status == 200 and "json" in ctype.lower():
                try:
                    jobj = json.loads(body_out.decode("utf-8"))
                    if isinstance(jobj, dict):
                        if proto_shimmed:
                            jobj = anthropic_to_openai_response(jobj, model=model)
                        jobj.setdefault("chimera_relay_via", f"{chosen_base}{sub_ep}")
                        # Detect silent fake-empty 200 antibody!
                        chs = jobj.get("choices")
                        if isinstance(chs, list) and chs and isinstance(chs[0], dict):
                            msg = chs[0].get("message") or {}
                            if isinstance(msg, dict) and not (msg.get("content") or msg.get("reasoning_content") or msg.get("tool_calls")):
                                fault_detected = "fake_empty_200"
                                try:
                                    self.blackbox.record_forensic(
                                        "model_fault",
                                        {"turn_id": turn_id, "model": model, "fault": "fake_empty_200", "upstream": chosen_base},
                                    )
                                except Exception:
                                    pass
                        body_out = json.dumps(jobj, ensure_ascii=False).encode("utf-8")
                        if tquota_memo_on and fault_detected == "ok":
                            try:
                                from .tquota_outer_ring import get_tquota_outer_hub
                                get_tquota_outer_hub().memo.put(body, jobj)
                            except Exception:
                                pass
                except Exception:
                    pass
            if model:
                self._dna.record_runtime_outcome(
                    model,
                    ok=(resp.status == 200 and fault_detected == "ok"),
                    latency_ms=(time.perf_counter() - t_req_start) * 1000.0,
                    fault_class=("" if fault_detected == "ok" else fault_detected),
                )
            handler.send_response(resp.status)
            handler.send_header("Content-Type", "application/json" if proto_shimmed else ctype)
            handler.send_header("Content-Length", str(len(body_out)))
            handler.send_header("X-Chimera-Conduit", "hydra-json")
            handler.send_header("X-Chimera-Upstream", chosen_base)
            handler.send_header("X-Chimera-Turn-Id", turn_id)
            handler.send_header("X-Chimera-Prefix-Clean", "1" if prefix_clean else "0")
            if tokens_saved_turn > 0:
                handler.send_header("X-Chimera-Tokens-Saved", str(tokens_saved_turn))
            if proto_shimmed:
                handler.send_header("X-Chimera-Protocol-Shim", "anthropic->openai")
            if self_healed_tag:
                handler.send_header("X-Chimera-Self-Healed", self_healed_tag)
            if prefix_root:
                handler.send_header("X-Chimera-Prefix-Root", prefix_root)
            if sticky_key:
                handler.send_header("X-Chimera-Prefix-Sticky", sticky_key)
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.wfile.write(body_out)
            handler.wfile.flush()
            self._record_turn_state(
                turn_id,
                {
                    "status": "completed" if 200 <= resp.status < 300 else "error",
                    "http_status": resp.status,
                    "bytes_streamed": len(body_out),
                    "ended_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                },
            )
            return True

        # 4. Zero-Copy SSE Pass-Through + 16ms Frame Coalescer + Precognition Tap + Detached Immortal Harvest
        with self._openai_conduit_lock:
            self._openai_conduit_stats["streams_total"] += 1
        if symbiote is not None and turn_key:
            try:
                symbiote.register_immortal(turn_key, meta={"model": model, "turn_id": turn_id})
            except Exception:
                pass

        try:
            handler.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

        handler.send_response(200)
        handler.send_header("Content-Type", ctype)
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Transfer-Encoding", "chunked")
        handler.send_header("Connection", "close")
        handler.send_header("X-Chimera-Conduit", "hydra-sse")
        handler.send_header("X-Chimera-Immortal", "LIVE")
        handler.send_header("X-Chimera-Upstream", chosen_base)
        handler.send_header("X-Chimera-Turn-Id", turn_id)
        handler.send_header("X-Chimera-Prefix-Clean", "1" if prefix_clean else "0")
        handler.send_header("X-Chimera-Coalesce-Ms", str(coalesce_ms))
        if prefix_root:
            handler.send_header("X-Chimera-Prefix-Root", prefix_root)
        if sticky_key:
            handler.send_header("X-Chimera-Prefix-Sticky", sticky_key)
        if self_healed_tag:
            handler.send_header("X-Chimera-Self-Healed", self_healed_tag)
        handler.end_headers()
        handler.wfile.flush()

        q: _queue.Queue[bytes | None] = _queue.Queue(maxsize=64)
        client_gone = threading.Event()
        abort_upstream = threading.Event()
        harvest_lock = threading.Lock()
        detached_flag = [False]
        reader_done = [False]
        harvest_buf = bytearray()
        max_harvest_bytes = 2 * 1024 * 1024
        read_err: list[str] = []

        precog_tap = None
        if precog_enabled:
            from .precog_conduit import PrecognitionStreamTap

            precog_tap = PrecognitionStreamTap(
                self._precog_pool,
                turn_id=turn_id,
                session_id=session_id or "default",
                workspace_root=workspace_root,
                allow_exec=precog_exec,
                pulse_fn=lambda topic, payload: self.pulse.publish(topic, payload, app="hydra-conduit", relay=False),
            )
            with self._openai_conduit_lock:
                self._openai_conduit_stats["precog_taps"] += 1

        def _commit_detached_harvest() -> None:
            if harvest_buf and symbiote is not None and turn_key:
                try:
                    symbiote.complete_immortal(
                        turn_key,
                        bytes(harvest_buf),
                        detached_harvest=True,
                        cut="completed",
                        model=model,
                    )
                    with self._openai_conduit_lock:
                        self._openai_conduit_stats["immortal_completed"] += 1
                    self._record_turn_state(
                        turn_id,
                        {"status": "detached_completed", "ended_at": datetime.now().astimezone().isoformat(timespec="seconds")},
                    )
                except Exception:
                    pass

        def _upstream_reader() -> None:
            try:
                while not abort_upstream.is_set():
                    chunk = resp.read1(8192)
                    if not chunk:
                        break
                    if len(harvest_buf) + len(chunk) <= max_harvest_bytes:
                        harvest_buf.extend(chunk)
                    if not client_gone.is_set():
                        while not client_gone.is_set() and not abort_upstream.is_set():
                            try:
                                q.put(chunk, timeout=0.5)
                                break
                            except _queue.Full:
                                continue
                        # Strictly AFTER q.put(chunk) -> 0ms TTFT cost & read-only zero-mutation tap!
                        if precog_tap is not None and not client_gone.is_set():
                            try:
                                precog_tap.feed(chunk)
                            except Exception:
                                pass
            except Exception as exc:
                read_err.append(str(exc))
            finally:
                if precog_tap is not None:
                    hints_here = int(precog_tap.hints_fired)
                    precog_tap.close()
                    if hints_here:
                        with self._openai_conduit_lock:
                            self._openai_conduit_stats["precog_hints"] += hints_here
                with harvest_lock:
                    reader_done[0] = True
                    should_commit = bool(detached_flag[0])
                if should_commit:
                    _commit_detached_harvest()
                    try:
                        self._detached_harvest_sem.release()
                    except ValueError:
                        pass
                try:
                    q.put_nowait(None)
                except _queue.Full:
                    pass
                try:
                    conn.close()
                except Exception:
                    pass

        reader_t = threading.Thread(target=_upstream_reader, name="chimera-sse-reader", daemon=True)
        reader_t.start()

        pending = bytearray()
        first_chunk_sent = False
        saw_done = False
        last_flush = time.monotonic()
        chunks_in = 0
        flushes_out = 0
        bytes_out = 0

        def _flush_pending() -> None:
            nonlocal last_flush, flushes_out, bytes_out
            if not pending:
                return
            frame = bytes(pending)
            pending.clear()
            handler.wfile.write(f"{len(frame):x}\r\n".encode("ascii") + frame + b"\r\n")
            handler.wfile.flush()
            last_flush = time.monotonic()
            flushes_out += 1
            bytes_out += len(frame)

        try:
            while True:
                if pending and coalesce_s > 0:
                    rem = coalesce_s - (time.monotonic() - last_flush)
                    if rem <= 0:
                        _flush_pending()
                        continue
                    try:
                        item = q.get(timeout=rem)
                    except _queue.Empty:
                        _flush_pending()
                        continue
                else:
                    try:
                        item = q.get(timeout=300.0)
                    except _queue.Empty:
                        break

                if item is None:
                    _flush_pending()
                    break

                chunks_in += 1
                if b"[DONE]" in item:
                    saw_done = True
                pending.extend(item)

                # Flush immediately on chunk #1 (0ms TTFT penalty), on [DONE], on >=4KB, or when coalescing off
                if (not first_chunk_sent) or saw_done or coalesce_s <= 0 or len(pending) >= 4096:
                    _flush_pending()
                    first_chunk_sent = True

            handler.wfile.write(b"0\r\n\r\n")
            handler.wfile.flush()
            abort_upstream.set()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            # Client aborted mid-stream -> promote reader thread into Detached Immortal Harvest!
            if (not saw_done) and symbiote is not None and turn_key:
                commit_now = False
                handed_off = False
                with harvest_lock:
                    if reader_done[0]:
                        commit_now = True
                    elif self._detached_harvest_sem.acquire(blocking=False):
                        detached_flag[0] = True
                        handed_off = True
                client_gone.set()
                if handed_off:
                    with self._openai_conduit_lock:
                        self._openai_conduit_stats["immortal_detached"] += 1
                elif commit_now:
                    with self._openai_conduit_lock:
                        self._openai_conduit_stats["immortal_detached"] += 1
                    _commit_detached_harvest()
                else:
                    abort_upstream.set()
                    try:
                        conn.close()
                    except Exception:
                        pass
            else:
                abort_upstream.set()
                client_gone.set()
                try:
                    conn.close()
                except Exception:
                    pass
        finally:
            with self._openai_conduit_lock:
                self._openai_conduit_stats["sse_chunks_in"] += chunks_in
                self._openai_conduit_stats["sse_flushes_out"] += flushes_out
                self._openai_conduit_stats["bytes_streamed"] += bytes_out
            turn_status = "detached" if detached_flag[0] else ("completed" if saw_done or not client_gone.is_set() else "aborted")
            if model:
                self._dna.record_runtime_outcome(
                    model,
                    ok=(bytes_out > 0 and not read_err),
                    latency_ms=(time.perf_counter() - t_req_start) * 1000.0,
                    fault_class=("" if (bytes_out > 0 and not read_err) else ("fake_empty_200" if not read_err else "network")),
                )
            self._record_turn_state(
                turn_id,
                {
                    "status": turn_status,
                    "http_status": 200,
                    "bytes_streamed": bytes_out,
                    "saw_done": saw_done,
                    "ended_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                },
            )
            try:
                self.pulse.publish(
                    "llm.turn_end",
                    {"turn_id": turn_id, "status": turn_status, "bytes_streamed": bytes_out, "saw_done": saw_done},
                    app="hydra-conduit",
                    relay=False,
                )
            except Exception:
                pass

        return True

    def handle_bios_get_stream(
        self,
        handler: Any,
        parsed: urllib.parse.ParseResult,
        headers: Any,
    ) -> bool:
        """Serve non-JSON CHIMERA-BIOS GET endpoints: Spore PWA HTML and live SSE pulse stream."""
        path = parsed.path
        if path not in ("/v1/bios/spore", "/v1/bios/stream"):
            return False

        if not self._cartridge_enabled.get("bios", True):
            raw_err = json.dumps({"ok": False, "error": "cartridge_disabled:bios"}).encode("utf-8")
            handler.send_response(503)
            handler.send_header("Content-Type", "application/json; charset=utf-8")
            handler.send_header("Content-Length", str(len(raw_err)))
            handler.end_headers()
            handler.wfile.write(raw_err)
            return True

        qs = urllib.parse.parse_qs(parsed.query)
        if path == "/v1/bios/spore":
            anchor_override = (qs.get("anchor") or [""])[0].strip()
            html = self.bios.spore_pwa_html(anchor_url=anchor_override)
            raw_html = html.encode("utf-8")
            handler.send_response(200)
            handler.send_header("Content-Type", "text/html; charset=utf-8")
            handler.send_header("Cache-Control", "no-cache")
            handler.send_header("Content-Length", str(len(raw_html)))
            handler.end_headers()
            handler.wfile.write(raw_html)
            handler.wfile.flush()
            return True

        # GET /v1/bios/stream -> bounded or live SSE (text/event-stream)
        once = (qs.get("once") or ["0"])[0].strip().lower() in ("1", "true", "yes")
        max_ev_raw = (qs.get("max_events") or [""])[0].strip()
        bounded = once or bool(max_ev_raw)
        if once:
            max_events = 1
        elif max_ev_raw.isdigit():
            max_events = max(1, min(100, int(max_ev_raw)))
        else:
            max_events = 30
        int_raw = (qs.get("interval_ms") or [""])[0].strip()
        if int_raw.isdigit():
            interval_ms = max(20, min(10000, int(int_raw)))
        else:
            interval_ms = 80 if bounded else 2000

        try:
            handler.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.wfile.flush()

        for idx in range(max_events):
            try:
                frame = self.bios.pulse(context="sse_stream")
                payload = json.dumps(frame, separators=(",", ":"), ensure_ascii=False)
                chunk = f"id: {frame.get('seq', idx + 1)}\ndata: {payload}\n\n".encode("utf-8")
                handler.wfile.write(chunk)
                handler.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                break
            if idx + 1 < max_events:
                time.sleep(interval_ms / 1000.0)
        return True


def render_smi(smi_data: dict[str, Any]) -> str:
    """Format nvidia-smi style terminal overview of the live CHIMERA Substrate."""
    caps = smi_data.get("capabilities") or {}
    zw = caps.get("zero_weight") or {}
    eg = smi_data.get("egress") or {}
    pl = smi_data.get("pulse") or {}
    sr = smi_data.get("search") or {}
    bb = smi_data.get("blackbox") or {}
    vg = smi_data.get("vgpu") or {}
    jb = smi_data.get("jobs") or {}
    br = smi_data.get("browser") or {}
    zg = smi_data.get("zygote") or {}
    cn = smi_data.get("canary") or {}
    vq = smi_data.get("vault_sql") or {}
    gh = smi_data.get("ghost") or {}
    hd = smi_data.get("hyper_desk") or {}
    cs = smi_data.get("cosmos") or {}
    om = smi_data.get("omega") or {}
    gpu = vg.get("gpu") or {}
    colab_n = int(vg.get("colab_online", 0))
    ccli = vg.get("colab_cli") or {}
    auto_lbl = str((ccli.get("autonomous") or {}).get("mode_label") or "")
    if ccli.get("available") and ccli.get("balance_cu") is not None:
        colab_tag = f"Colab:{float(ccli['balance_cu']):.0f}CU[{auto_lbl or 'AUTO'}]"
    else:
        colab_tag = f"Colab:{colab_n}"
    gpu_desc = (
        f"{colab_tag} | {gpu.get('name','GPU')[:11]} {gpu.get('util_pct',0):.0f}% {gpu.get('temp_c',0):.0f}C"
        if gpu.get("present")
        else f"{colab_tag} | AVX2/peer"
    )
    apps = smi_data.get("apps") or []
    unlinked = smi_data.get("unlinked_ports") or []

    lines = [
        "+" + "-" * 78 + "+",
        f"| CHIMERA-SMI v{caps.get('package_version') or caps.get('version') or __version__:<8} | Node: {caps.get('node_name', '?'):<14} ({caps.get('role', '?'):<10}) | PID: {caps.get('pid', 0):<8} |",
        "+" + "-" * 78 + "+",
        f"| Anchor : {caps.get('anchor_url', ''):<34} | RAM : {zw.get('daemon_ram_mb', 0):>6.2f} / {zw.get('ram_budget_mb', 80):.0f} MB    |",
        f"| Proxy  : {caps.get('egress_proxy_url', ''):<34} | Peer: {caps.get('peer_name') or '(local)':<18} |",
        f"| Autold : {'INSTALLED' if (caps.get('autoload') or {}).get('installed') else 'OFF (run: chimera-tp autoload install)':<66} |",
        "+" + "-" * 78 + "+",
        "| CARTRIDGES                                                                   |",
        f"|  [ON] egress_membrane : req={eg.get('requests_total',0):<5} hit={eg.get('hit_rate_pct',0):>5.1f}% dlp={eg.get('dlp_blocked',0):<3} saved={eg.get('bytes_saved',0):>8} B |",
        f"|  [ON] pulse_bus       : seq={pl.get('latest_seq',0):<5} buf={pl.get('buffered_events',0):<4} kv={pl.get('kv_entries',0):<4} relayed={pl.get('relayed_to_peer',0):<6} |",
        f"|  [ON] hybrid_search   : docs={sr.get('docs',0):<5} ns={sr.get('namespaces',0):<4} q={sr.get('queries',0):<5} avx2_vsa={str(sr.get('vsa_avx2_enabled')):<7} |",
        f"|  [ON] flight_recorder : frames={bb.get('buffered_frames',0):<4}/{bb.get('max_frames',0):<4} freezes={bb.get('freezes',0):<4} (0-disk-write ring)   |",
        f"|  [ON] vgpu_pareto     : ready={str(vg.get('gpu_ready',False)):<5} {gpu_desc:<43}|",
        f"|  [ON] immortal_jobs   : jobs={jb.get('total_jobs',0):<4} done={jb.get('completed_jobs',0):<4} steps={jb.get('completed_steps',0):<5} dup_skip={jb.get('duplicate_steps_skipped',0):<5}|",
        f"|  [ON] browser_grid    : bin={str(br.get('binary_found',False)):<5} running={str(br.get('running',False)):<5} sessions={br.get('active_sessions',0):<3} (0MB idle)  |",
        f"|  [ON] zygote_canary   : mode={zg.get('mode','?'):<17} execs={zg.get('executions',0):<4} canary_runs={cn.get('runs',0):<3} |",
        f"|  [ON] vault_sql       : dbs={vq.get('db_count',0):<4} syncs={vq.get('syncs',0):<4} queries={vq.get('queries',0):<5} saved={vq.get('bytes_saved',0):>7} B |",
        f"|  [ON] ghost_bubble    : open={gh.get('open_bubbles',0):<3} runs={gh.get('runs',0):<4} commits={gh.get('commits',0):<4} discards={gh.get('discards',0):<4}   |",
        f"|  [ON] hyper_desk      : auto={'ON' if (hd.get('autonomic') or {}).get('running') else 'OFF':<3} wall={hd.get('silicon_wall_pinned_procs',0):<2} cryo={hd.get('cryo_passes',0):<3} reap={hd.get('orphans_reaped',0):<2} dec={((hd.get('autonomic') or {}).get('decisions',0)):<3} |",
        f"|  [ON] cosmos_entity   : omni={((cs.get('omni_memory') or {}).get('log_entries',0)):<4} cas={((cs.get('zero_env') or {}).get('envs',0)):<3} ssi={cs.get('ssi_tasks',0):<3} regime={str((cs.get('thermodynamic') or {}).get('regime','?'))[:13]:<13}|",
        f"|  [ON] omega_entity    : ept={om.get('ept_unique_pages',0):<4} akashic={om.get('akashic_hits',0):<4} gen={((om.get('active_genome') or {}).get('generation',1)):<3} mode={str(om.get('ring_minus_1_mode','?'))[:14]:<14}|",
        "+" + "-" * 78 + "+",
        f"| ATTACHED & LINKED APPS ({len(apps)})                                                   |",
    ]
    if not apps:
        lines.append("|  (none yet — run: chimera-tp link <project_dir> or chimera-tp run --app ...) |")
    else:
        for a in apps[:12]:
            st = "ONLINE" if a.get("online") else "LINKED"
            lines.append(
                f"|  [{st:<6}] {a.get('app',''):<18} port={a.get('port',0):<5} mode={a.get('attach_mode',''):<12} {a.get('domain',''):<20}|"
            )
    if unlinked:
        ports_str = ", ".join(f":{u['port']}" + (f"({u['process']})" if u.get("process") else "") for u in unlinked[:6])
        lines.append("+" + "-" * 78 + "+")
        lines.append(f"| UNLINKED LOCAL PORTS: {ports_str[:54]:<54} |")
    lines.append("+" + "-" * 78 + "+")
    return "\n".join(lines)
