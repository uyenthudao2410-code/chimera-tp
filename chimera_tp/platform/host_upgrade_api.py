"""Strictly Lazy-Loaded Unified HTTP Router for CHIMERA-TP Host-Upgrade Organs.

Serves ``/v1/host_upgrade/status`` and ``/v1/host_upgrade/action`` (plus
dedicated action sub-routes ``/v1/host_upgrade/<action>``) with:
  - **Law 7 (0 B boot RSS):** Never imported by ``chimera_tp`` at boot; every
    sibling module (``boot_conductor``, ``cdp_cryo``, ``usn_journal_index``,
    ``shm_spine``, ``ram_sponge``) is itself imported strictly on first use.
  - **Law 6 (Evidence-Gated Rollback):** Every mutating action defaults to
    ``dry_run=True`` and ``auto_activated=False``; ``ram_sponge`` strictly
    enforces Shadow-only mode (``auto_activated=False``, cap ``<= 4.0 GiB``).
  - **Law 2 (Zero-Choke Kernel Law):** Exposes unified homogeneous P-core
    telemetry, ``kernel_exorcist`` Law-2 policy, and ``iron_cage`` adaptive
    sweeper telemetry without hard affinity pinning, EcoQoS, or CPU throttling.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import threading
import time
from typing import Any

SUPPORTED_ACTIONS: tuple[str, ...] = (
    "law2_reflex",
    "cdp_cryo",
    "boot_wave",
    "usn_query",
    "shm_publish",
    "ram_sponge",
)


def _fast_probe_cdp_ports(
    ports: tuple[int, ...] = (9222, 9223),
    *,
    host: str = "127.0.0.1",
    timeout_s: float = 0.04,
) -> dict[str, dict[str, Any]]:
    """Non-blocking loopback TCP probe for local Chrome/Edge CDP debug ports."""
    out: dict[str, dict[str, Any]] = {}
    for port in ports:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout_s)
        t0 = time.perf_counter()
        try:
            open_ok = sock.connect_ex((host, int(port))) == 0
        except OSError:
            open_ok = False
        finally:
            try:
                sock.close()
            except OSError:
                pass
        out[str(port)] = {
            "host": host,
            "port": int(port),
            "listening": open_ok,
            "probe_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    return out


class HostUpgradeRouter:
    """Lazy coordinator for ``/v1/host_upgrade/*`` endpoints on ``PlatformSubstrate``."""

    def __init__(self, substrate: Any) -> None:
        self._substrate = substrate
        self._lock = threading.RLock()
        self._boot_conductor: Any | None = None
        self._cdp_cryo: Any | None = None
        self._usn_index: Any | None = None
        self._shm_bus: Any | None = None

    def close(self) -> None:
        with self._lock:
            for attr in ("_boot_conductor", "_shm_bus"):
                obj = getattr(self, attr, None)
                if obj is not None:
                    try:
                        obj.close()
                    except Exception:
                        pass
                    setattr(self, attr, None)

    # ------------------------------------------------------------------
    # Strictly lazy per-organ accessors (imported only on first call)
    # ------------------------------------------------------------------

    def _boot_manifest_path(self) -> Path:
        return Path.home() / ".chimera" / "boot_waves.json"

    def _get_boot_conductor(self) -> Any:
        with self._lock:
            if self._boot_conductor is None:
                from .boot_conductor import BootWaveManifest, ChronoStaggerConductor

                mp = self._boot_manifest_path()
                if mp.is_file():
                    try:
                        manifest = BootWaveManifest.load(mp)
                    except Exception:
                        manifest = BootWaveManifest.default_win_desktop_manifest()
                else:
                    manifest = BootWaveManifest.default_win_desktop_manifest()
                self._boot_conductor = ChronoStaggerConductor(
                    manifest=manifest,
                    auto_activated=False,
                )
            return self._boot_conductor

    def _get_cdp_cryo(self) -> Any:
        with self._lock:
            if self._cdp_cryo is None:
                from .cdp_cryo import CdpCryoGovernor

                self._cdp_cryo = CdpCryoGovernor()
            return self._cdp_cryo

    def _get_usn_index(self) -> Any:
        with self._lock:
            if self._usn_index is None:
                from .usn_journal_index import UsnJournalIndex

                self._usn_index = UsnJournalIndex()
            return self._usn_index

    def _get_shm_bus(
        self,
        *,
        bus_name: str | None = None,
        shm_dir: str | Path | None = None,
    ) -> tuple[Any, bool]:
        """Return ``(bus, ephemeral)``. Default bus is cached; custom names are ephemeral."""
        from .shm_spine import DEFAULT_BUS_NAME, SharedMemoryHyperBus

        if (bus_name is not None and bus_name != DEFAULT_BUS_NAME) or shm_dir is not None:
            return (
                SharedMemoryHyperBus(
                    name=bus_name or DEFAULT_BUS_NAME,
                    create_fresh=False,
                    shm_dir=shm_dir,
                ),
                True,
            )
        with self._lock:
            if self._shm_bus is None:
                self._shm_bus = SharedMemoryHyperBus(name=DEFAULT_BUS_NAME, create_fresh=False)
            return self._shm_bus, False

    def _get_iron_cage_status(self) -> dict[str, Any]:
        daemon = getattr(self._substrate, "daemon", None)
        omega = getattr(daemon, "_omega_spine", None) if daemon is not None else None
        if omega is None and daemon is not None:
            try:
                omega = getattr(daemon, "omega_spine", None)
            except Exception:
                omega = None
        if omega is not None and getattr(omega, "iron_cage", None) is not None:
            try:
                return dict(omega.iron_cage.status())
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        try:
            from ..omega_spine.iron_cage import compute_worker_affinity_mask

            mask = int(compute_worker_affinity_mask())
            return {
                "ok": True,
                "sweeper_active": False,
                "sweeper_adaptive": True,
                "cpu_count": int(os.cpu_count() or 1),
                "worker_affinity_mask": mask,
                "worker_affinity_hex": hex(mask),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ------------------------------------------------------------------
    # GET /v1/host_upgrade/status
    # ------------------------------------------------------------------

    def status(self, qs: dict[str, list[str]] | None = None) -> dict[str, Any]:
        qs = qs or {}
        audit_db = (qs.get("audit_db") or ["0"])[0] in ("1", "true", "yes")
        probe_cdp = (qs.get("probe_cdp") or ["1"])[0] not in ("0", "false", "no")

        # 1) kernel_exorcist (Law-2 governor + reflex ledger)
        try:
            ke_raw = self._substrate.kernel_exorcist.status()
            ke_section: dict[str, Any] = {
                "ok": bool(ke_raw.get("ok", True)),
                "engine": ke_raw.get("engine"),
                "homogeneous_pcore_cpu": ke_raw.get("homogeneous_pcore_cpu"),
                "law2_policy": ke_raw.get("law2_policy"),
                "reflex_active_count": ke_raw.get("reflex_active_count", 0),
                "reflex_exempt_exes": ke_raw.get("reflex_exempt_exes", []),
                "reflex_exempt_pids": ke_raw.get("reflex_exempt_pids", []),
                "gulag_caged_pids": ke_raw.get("gulag_caged_pids", []),
                "onedrive_dam_active": ke_raw.get("onedrive_dam_active", False),
                "stats": ke_raw.get("stats", {}),
            }
        except Exception as exc:
            ke_section = {"ok": False, "error": str(exc)}

        # 2) iron_cage adaptive sweeper telemetry
        ic_section = self._get_iron_cage_status()

        # 3) Unified homogeneous P-core telemetry (Law 2)
        homogeneous_pcore: dict[str, Any] = {
            "homogeneous_pcore_cpu": ke_section.get("homogeneous_pcore_cpu"),
            "law2_policy": ke_section.get("law2_policy"),
            "cpu_count": ic_section.get("cpu_count", int(os.cpu_count() or 1)),
            "worker_affinity_mask": ic_section.get("worker_affinity_mask"),
            "worker_affinity_hex": ic_section.get("worker_affinity_hex"),
            "hard_affinity_pinning_enabled": False,
            "eco_qos_enabled": False,
            "procthrottlemax_mutation_allowed": False,
            "adaptive_sweeper": {
                "active": bool(ic_section.get("sweeper_active", False)),
                "adaptive": bool(ic_section.get("sweeper_adaptive", True)),
                "current_interval_s": ic_section.get("sweeper_current_interval_s"),
                "min_interval_s": ic_section.get("sweeper_min_interval_s"),
                "max_interval_s": ic_section.get("sweeper_max_interval_s"),
                "calm_streak": ic_section.get("sweeper_calm_streak"),
                "backoff_steps": ic_section.get("sweeper_backoff_steps"),
                "snap_resets": ic_section.get("sweeper_snap_resets"),
                "host_memory_load_pct": ic_section.get("host_memory_load_pct"),
            },
        }

        # 4) boot_conductor (Organ 4+5 Chrono-Stagger & Ghost-Port Registry)
        try:
            conductor = self._get_boot_conductor()
            mp = self._boot_manifest_path()
            boot_section: dict[str, Any] = {
                **conductor.status(),
                "manifest_path": str(mp),
                "manifest_exists_on_disk": mp.is_file(),
                "quiescence": conductor.gate.status(),
            }
        except Exception as exc:
            boot_section = {"ok": False, "error": str(exc)}

        # 5) cdp_cryo (One-Brain Chromium CDP tab governor)
        try:
            cdp = self._get_cdp_cryo()
            cdp_section: dict[str, Any] = dict(cdp.status())
            if probe_cdp:
                cdp_section["live_ports"] = _fast_probe_cdp_ports((9222, 9223))
        except Exception as exc:
            cdp_section = {"ok": False, "error": str(exc)}

        # 6) usn_journal_index (NTFS $MFT / USN instant indexer)
        try:
            from .usn_journal_index import build_search_indexer_retirement_manifest

            usn = self._get_usn_index()
            usn_section: dict[str, Any] = {
                "ok": True,
                "stats": usn.stats(),
                "search_indexer_retirement": build_search_indexer_retirement_manifest(dry_run=True),
            }
        except Exception as exc:
            usn_section = {"ok": False, "error": str(exc)}

        # 7) shm_spine (64 KiB SharedMemoryHyperBus + SQLite WAL optimizer)
        try:
            from .shm_spine import BUS_SIZE_BYTES, DEFAULT_BUS_NAME, SqliteWalOptimizer

            bus, ephemeral = self._get_shm_bus()
            try:
                hdr = bus.read_header()
                integrity = bus.verify_integrity()
            finally:
                if ephemeral:
                    bus.close()
            wal_opt = SqliteWalOptimizer()
            shm_section: dict[str, Any] = {
                "ok": bool(integrity.get("ok", True)),
                "bus_name": DEFAULT_BUS_NAME,
                "size_bytes": BUS_SIZE_BYTES,
                "header": hdr,
                "integrity": integrity,
                "sqlite_wal": {
                    "target_pragmas": wal_opt.target_pragmas(),
                    "default_search_dirs": [str(p) for p in wal_opt.default_daemon_search_dirs()],
                    "audit": wal_opt.audit_daemon_databases() if audit_db else None,
                },
            }
        except Exception as exc:
            shm_section = {"ok": False, "error": str(exc)}

        # 8) ram_sponge (Shadow-mode <= 4 GiB volatile cache + DevDrive + svhome airlock)
        try:
            from .ram_sponge import (
                RAM_SPONGE_HARD_CAP_GIB,
                DevDriveTeleportPlan,
                RamSpongeController,
                SvhomeCloudAirlockSpec,
            )

            sponge = RamSpongeController(cap_gib=3.0, auto_activated=False)
            ops_dir = getattr(getattr(self._substrate, "daemon", None), "ops_dir", None)
            teleport = DevDriveTeleportPlan(ops_dir=ops_dir)
            airlock = SvhomeCloudAirlockSpec(auto_deploy=False)
            ram_section: dict[str, Any] = {
                "ok": True,
                "mode": sponge.mode,
                "auto_activated": False,
                "cap_gib": sponge.cap_gib,
                "hard_cap_gib": RAM_SPONGE_HARD_CAP_GIB,
                "shadow_manifest": sponge.build_shadow_manifest(),
                "dev_drive": teleport._dev_drive_info(),
                "svhome_airlock_policy": airlock.peer_guard_policy(),
            }
        except Exception as exc:
            ram_section = {"ok": False, "error": str(exc)}

        return {
            "ok": True,
            "schema": "chimera.host_upgrade.status.v1",
            "ts": round(time.time(), 3),
            "dry_run_default": True,
            "auto_activated": False,
            "laws": {
                "law2_zero_choke": True,
                "law6_shadow_default": True,
                "law7_lazy_0b_boot_rss": True,
            },
            "homogeneous_pcore": homogeneous_pcore,
            "boot_conductor": boot_section,
            "kernel_exorcist": ke_section,
            "iron_cage": ic_section,
            "cdp_cryo": cdp_section,
            "usn_journal_index": usn_section,
            "shm_spine": shm_section,
            "ram_sponge": ram_section,
        }

    # ------------------------------------------------------------------
    # POST /v1/host_upgrade/action & /v1/host_upgrade/<action>
    # ------------------------------------------------------------------

    def dispatch_action(self, action: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        act = str(action or "").strip().lower()
        if act not in SUPPORTED_ACTIONS:
            return 400, {
                "ok": False,
                "error": f"unknown_host_upgrade_action:{act}",
                "supported_actions": list(SUPPORTED_ACTIONS),
            }

        # Strict Law 6 defaults: dry_run=True and auto_activated=False unless explicitly opted-in.
        dry_run = bool(body.get("dry_run", True))
        auto_activated = bool(body.get("auto_activated", False))
        effective_live = (not dry_run) and auto_activated

        if act == "law2_reflex":
            return self._act_law2_reflex(body, dry_run=dry_run, effective_live=effective_live)
        if act == "cdp_cryo":
            return self._act_cdp_cryo(body, dry_run=dry_run, effective_live=effective_live)
        if act == "boot_wave":
            return self._act_boot_wave(body, dry_run=dry_run)
        if act == "usn_query":
            return self._act_usn_query(body)
        if act == "shm_publish":
            return self._act_shm_publish(body, dry_run=dry_run)
        if act == "ram_sponge":
            return self._act_ram_sponge(body, auto_activated=auto_activated)
        return 400, {"ok": False, "error": f"unhandled_action:{act}"}

    def _act_law2_reflex(
        self,
        body: dict[str, Any],
        *,
        dry_run: bool,
        effective_live: bool,
    ) -> tuple[int, dict[str, Any]]:
        ke = self._substrate.kernel_exorcist
        sub = str(body.get("sub_action") or "evaluate").strip().lower()
        if sub == "rollback_check":
            res = ke.verify_and_rollback_if_degraded(
                pids=body.get("pids"),
                current_processor_queue=body.get("current_processor_queue"),
                current_latency_ms=body.get("current_latency_ms"),
                max_queue_delta=float(body.get("max_queue_delta", 2.0)),
                max_queue_abs=float(body.get("max_queue_abs", 12.0)),
                max_latency_delta_ms=float(body.get("max_latency_delta_ms", 8.0)),
                exempt_by_exe=bool(body.get("exempt_by_exe", True)),
            )
            return (200 if res.get("ok", True) else 400), {
                "action": "law2_reflex",
                "sub_action": sub,
                "dry_run": dry_run,
                "auto_activated": effective_live,
                **res,
            }
        if sub == "enforce":
            res = ke.enforce_all(
                dry_run=dry_run,
                trim_hydra=bool(body.get("trim_hydra", True)),
                trim_onedrive_ws=bool(body.get("trim_onedrive_ws", False)),
            )
            return (200 if res.get("ok", True) else 400), {
                "action": "law2_reflex",
                "sub_action": sub,
                "dry_run": dry_run,
                "auto_activated": effective_live,
                **res,
            }
        raw_procs = body.get("procs")
        norm_procs: list[dict[str, Any]] | None = None
        if isinstance(raw_procs, list):
            # Live process protection depends on OS-observed names and ancestry.
            if effective_live:
                return 400, {"ok": False, "error": "process_snapshot_is_preview_only"}
            norm_procs = []
            for item in raw_procs:
                if not isinstance(item, dict) or "pid" not in item:
                    continue
                norm = dict(item)
                try:
                    norm["pid"] = int(norm["pid"])
                    norm["ppid"] = int(norm.get("ppid") or 0)
                except (TypeError, ValueError, OverflowError):
                    return 400, {"ok": False, "error": "invalid_process_lineage"}
                if "exe" not in norm:
                    norm["exe"] = str(norm.get("name") or "")
                if "iops_per_s" not in norm and "diops_dt" not in norm and "io_ops_per_s" in norm:
                    norm["iops_per_s"] = norm["io_ops_per_s"]
                norm_procs.append(norm)
        res = ke.evaluate_predictive_io_reflex(
            procs=norm_procs,
            user_interactive=body.get("user_interactive"),
            iops_threshold=float(body.get("iops_threshold", 500.0)),
            cpu_spike_pct=float(body.get("cpu_spike_pct", 30.0)),
            min_sustained_s=float(body.get("min_sustained_s", 0.0)),
            auto_activated=effective_live,
            processor_queue_length=body.get("processor_queue_length"),
            latency_ms=body.get("latency_ms"),
            protect_mmcss=bool(body.get("protect_mmcss", True)),
        )
        return (200 if res.get("ok", True) else 400), {
            "action": "law2_reflex",
            "sub_action": sub,
            "dry_run": dry_run,
            "auto_activated": effective_live,
            **res,
        }

    def _act_cdp_cryo(
        self,
        body: dict[str, Any],
        *,
        dry_run: bool,
        effective_live: bool,
    ) -> tuple[int, dict[str, Any]]:
        cdp = self._get_cdp_cryo()
        sub = str(body.get("sub_action") or "sweep").strip().lower()
        if sub == "discover":
            ports = body.get("ports")
            eps = cdp.discover_endpoints(ports=ports)
            return 200, {
                "ok": True,
                "action": "cdp_cryo",
                "sub_action": sub,
                "dry_run": dry_run,
                "auto_activated": effective_live,
                "endpoints": eps,
            }
        if sub == "one_brain_args":
            args = cdp.build_one_brain_args(
                profile_dir=body.get("profile_dir"),
                cache_dir=body.get("cache_dir"),
                disk_cache_size_bytes=int(body.get("disk_cache_size_bytes", 256 * 1024 * 1024)),
                cdp_port=int(body.get("cdp_port", 9222)),
            )
            return 200, {
                "ok": True,
                "action": "cdp_cryo",
                "sub_action": sub,
                "dry_run": dry_run,
                "auto_activated": False,
                "args": args,
            }
        if sub == "thaw_all":
            if dry_run:
                return 200, {
                    "ok": True,
                    "action": "cdp_cryo",
                    "sub_action": sub,
                    "dry_run": True,
                    "auto_activated": False,
                    "frozen_ledger": cdp.frozen_ledger(),
                }
            res = cdp.thaw_all()
            return 200, {"action": "cdp_cryo", "sub_action": sub, "dry_run": False, **res}

        res = cdp.sweep_idle_tabs(
            ports=body.get("ports"),
            targets=body.get("targets"),
            min_idle_s=float(body.get("min_idle_s", 180.0)),
            max_freeze_per_sweep=int(body.get("max_freeze_per_sweep", 8)),
            auto_activated=effective_live,
            dry_run=dry_run,
            probe_dom=bool(body.get("probe_dom", False)),
        )
        return (200 if res.get("ok", True) else 400), {
            "action": "cdp_cryo",
            "sub_action": sub,
            "dry_run": dry_run,
            "auto_activated": effective_live,
            **res,
        }

    def _act_boot_wave(
        self,
        body: dict[str, Any],
        *,
        dry_run: bool,
    ) -> tuple[int, dict[str, Any]]:
        conductor = self._get_boot_conductor()
        wave = body.get("wave")
        if wave is None:
            plan = conductor.plan()
            return 200, {
                "ok": True,
                "action": "boot_wave",
                "sub_action": "plan",
                "dry_run": True,
                "auto_activated": False,
                "plan": plan,
            }
        try:
            wave_num = int(wave)
        except (TypeError, ValueError):
            return 400, {"ok": False, "error": f"invalid_wave:{wave!r}"}
        res = conductor.step_wave(
            wave_num,
            dry_run=dry_run,
            wait_for_quiescence_s=float(body.get("wait_for_quiescence_s", 0.0)),
        )
        return (200 if res.get("ok", True) else 400), {
            "action": "boot_wave",
            "sub_action": "step_wave",
            "dry_run": dry_run,
            "auto_activated": not dry_run,
            **res,
        }

    def _act_usn_query(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        usn = self._get_usn_index()
        index_summary: dict[str, Any] | None = None
        root_raw = body.get("index_root") or body.get("root")
        if root_raw:
            root_path = Path(str(root_raw))
            if not root_path.exists():
                return 400, {"ok": False, "error": f"index_root_not_found:{root_path}"}
            max_depth = max(1, min(int(body.get("max_depth", 6)), 32))
            if root_path.is_dir() and len(root_path.parts) > 1 and not bool(body.get("force_usn", False)):
                index_summary = usn.scan_directory_fallback(root_path, max_depth=max_depth)
            else:
                index_summary = usn.index_volume(root_path, max_depth=max_depth)

        needle = str(body.get("query") or body.get("needle") or "").strip()
        t0 = time.perf_counter()
        hits = (
            usn.query(
                needle,
                mode=str(body.get("mode") or "auto"),
                limit=max(1, min(int(body.get("limit", 50)), 500)),
                dirs_only=bool(body.get("dirs_only", False)),
                files_only=bool(body.get("files_only", False)),
                match_path=bool(body.get("match_path", False)),
            )
            if needle
            else []
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return 200, {
            "ok": True,
            "action": "usn_query",
            "dry_run": True,
            "auto_activated": False,
            "query": needle,
            "count": len(hits),
            "latency_ms": latency_ms,
            "hits": hits,
            "index_summary": index_summary,
            "stats": usn.stats(),
        }

    def _act_shm_publish(
        self,
        body: dict[str, Any],
        *,
        dry_run: bool,
    ) -> tuple[int, dict[str, Any]]:
        from .shm_spine import MAX_SLOT_PAYLOAD_BYTES

        channel = str(body.get("channel") or "telemetry").strip()
        if not channel:
            return 400, {"ok": False, "error": "empty_shm_channel"}
        payload = body.get("payload")
        if payload is None:
            payload = {"ts": round(time.time(), 3), "source": "host_upgrade_api"}

        encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        compress = bool(body.get("compress", False))
        also_ring = bool(body.get("also_ring", False))
        if len(encoded) > MAX_SLOT_PAYLOAD_BYTES and not compress:
            return 400, {
                "ok": False,
                "error": f"payload_exceeds_slot_limit:{len(encoded)}>{MAX_SLOT_PAYLOAD_BYTES}",
            }

        bus, ephemeral = self._get_shm_bus(
            bus_name=body.get("bus_name"),
            shm_dir=body.get("shm_dir"),
        )
        try:
            if dry_run:
                return 200, {
                    "ok": True,
                    "action": "shm_publish",
                    "dry_run": True,
                    "auto_activated": False,
                    "published": False,
                    "would_publish": {
                        "channel": channel,
                        "payload_bytes": len(encoded),
                        "compress": compress,
                        "also_ring": also_ring,
                    },
                    "integrity": bus.verify_integrity(),
                }
            pub_res = bus.publish(channel, payload, compress=compress, also_ring=also_ring)
            readback = bus.read(channel)
            return 200, {
                "ok": bool(pub_res.get("ok", True)),
                "action": "shm_publish",
                "dry_run": False,
                "auto_activated": True,
                "published": True,
                "receipt": pub_res,
                "readback_crc_ok": readback is not None,
                "integrity": bus.verify_integrity(),
            }
        finally:
            if ephemeral:
                bus.close()

    def _act_ram_sponge(
        self,
        body: dict[str, Any],
        *,
        auto_activated: bool,
    ) -> tuple[int, dict[str, Any]]:
        from .ram_sponge import (
            DevDriveTeleportPlan,
            RamSpongeController,
            SvhomeCloudAirlockSpec,
        )

        if auto_activated:
            return 400, {
                "ok": False,
                "action": "ram_sponge",
                "error": "law6_violation:ram_sponge_shadow_only",
            }
        sub = str(body.get("sub_action") or "shadow_plan").strip().lower()
        if sub == "teleport_plan":
            ops_dir = getattr(getattr(self._substrate, "daemon", None), "ops_dir", None)
            planner = DevDriveTeleportPlan(ops_dir=ops_dir)
            cands = body.get("candidates")
            res = planner.plan(
                candidates=cands,
                discover_deps=bool(body.get("discover_deps", False)),
                max_repo_gb=float(body.get("max_repo_gb", 8.0)),
                dry_run=True,
            )
            return 200, {"action": "ram_sponge", "sub_action": sub, **res}
        if sub == "svhome_airlock":
            spec = SvhomeCloudAirlockSpec(auto_deploy=False)
            for folder in body.get("archive_folders") or []:
                if isinstance(folder, dict) and folder.get("local_path"):
                    spec.add_archive_folder(
                        str(folder["local_path"]),
                        remote_subpath=str(folder.get("remote_subpath") or ""),
                    )
            return 200, {
                "action": "ram_sponge",
                "sub_action": sub,
                **spec.build_manifest(dry_run=True),
            }

        cap_gib = float(body.get("cap_gib", 3.0))
        try:
            sponge = RamSpongeController(cap_gib=cap_gib, auto_activated=False)
        except ValueError as exc:
            return 400, {"ok": False, "action": "ram_sponge", "error": str(exc)}

        evaluations: list[dict[str, Any]] = []
        for target in body.get("targets") or []:
            if isinstance(target, dict):
                est = float(target.get("estimated_mb", target.get("requested_mib", 256.0)))
                ev = sponge.register_target(
                    str(target.get("path") or ""),
                    estimated_mb=est,
                )
            else:
                ev = sponge.register_target(str(target), estimated_mb=256.0)
            evaluations.append(ev)

        manifest = sponge.build_shadow_manifest(
            observed_nvme_write_gb=float(body.get("observed_nvme_write_gb", 15.0)),
            window_minutes=float(body.get("window_minutes", 25.0)),
        )
        return 200, {
            "ok": True,
            "action": "ram_sponge",
            "sub_action": sub,
            "dry_run": True,
            "auto_activated": False,
            "mode": sponge.mode,
            "evaluations": evaluations,
            "shadow_manifest": manifest,
        }


def _normalize_host_upgrade_path(path: str) -> str:
    raw = str(path or "").strip()
    if raw == "/v1/host-upgrade":
        return "/v1/host_upgrade"
    if raw.startswith("/v1/host-upgrade/"):
        return "/v1/host_upgrade/" + raw[len("/v1/host-upgrade/"):]
    return raw


def handle_host_upgrade_get(
    substrate: Any,
    path: str,
    qs: dict[str, list[str]],
) -> tuple[int, dict[str, Any]]:
    norm = _normalize_host_upgrade_path(path)
    router = substrate.host_upgrade_router
    if norm in ("/v1/host_upgrade", "/v1/host_upgrade/status"):
        return 200, router.status(qs)
    return 404, {"ok": False, "error": f"unknown_host_upgrade_route:{path}"}


def handle_host_upgrade_post(
    substrate: Any,
    path: str,
    body: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    norm = _normalize_host_upgrade_path(path)
    router = substrate.host_upgrade_router
    if norm == "/v1/host_upgrade/action":
        action = str(body.get("action") or "").strip().lower()
        return router.dispatch_action(action, body)
    prefix = "/v1/host_upgrade/"
    if norm.startswith(prefix):
        sub_action = norm[len(prefix):].strip("/").lower().replace("-", "_")
        if sub_action in SUPPORTED_ACTIONS:
            return router.dispatch_action(sub_action, body)
    return 404, {"ok": False, "error": f"unknown_host_upgrade_route:{path}"}
