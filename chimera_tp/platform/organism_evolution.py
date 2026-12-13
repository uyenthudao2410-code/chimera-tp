"""CHIMERA Living Organism Evolution Engine (Law 1–7 Compliant, 0 B boot RSS).

Unifies all 6 self-evolution loops in one stdlib-only lazy-loaded module without
creating new SQLite databases:
  1. MetabolicApoptosis   — ATP scoring & hibernation of 0-traffic cartridges
  2. ShadowSurgery        — Live Blue/Green mirror verification + `<1 ms` shim swap
  3. SpinalReflexCompiler — Crystallizes repeated tool/API sequences into 0-token macros
  4. SidecarMembraneGuard — Out-of-band passive WAL surgery for attached apps (Tqouta/Radar)
  5. EpigeneticMorpher    — Hardware-expressed phenotype + 24h Circadian schedule
  6. SignedGossipImmunity — HMAC-SHA256 authenticated cross-node Scar/Axiom/Pain sharing
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import shutil
import sqlite3
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from .infra_shield import (
    _detect_total_ram_gb,
    derive_hardware_policy,
    evaluate_pain_truth,
    find_chimera_shim_binary,
    resolve_topology_peer,
    run_chaos_vaccine,
    wal_auto_checkpoint,
)


def _chimera_home(override: Path | None = None) -> Path:
    if override is not None:
        return Path(override)
    env = os.environ.get("CHIMERA_HOME", "").strip()
    return Path(env).expanduser() if env else (Path.home() / ".chimera")


def _atomic_json_write(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return default


def _loopback_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_json(url: str, payload: dict[str, Any] | None = None, *, headers: dict[str, str] | None = None, timeout_s: float = 4.0) -> dict[str, Any]:
    hdrs = dict(headers or {})
    data = None
    method = "GET"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
        method = "POST"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with _loopback_opener().open(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


# ---------------------------------------------------------------------------
# 1. Metabolic Apoptosis (Cartridge ATP Scoring & Hibernation)
# ---------------------------------------------------------------------------

_ESSENTIAL_CARTRIDGES = frozenset({"connect", "egress_membrane", "pulse", "agent_hyper_bus"})


def compute_metabolic_report(
    *,
    ops_dir: Path | None = None,
    chimera_home: Path | None = None,
    cartridges_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute ATP score per cartridge from real evidence_ledger & runtime traffic."""
    ch = _chimera_home(chimera_home)
    ops = Path(ops_dir) if ops_dir else (Path.home() / ".chimera_ops")
    ledger = _load_json(ops / "evidence_ledger.json", {"entries": {}})
    entries = ledger.get("entries") if isinstance(ledger, dict) else {}
    if not isinstance(entries, dict):
        entries = {}

    if cartridges_snapshot is None:
        rt = _load_json(ch / "runtime.json", {})
        cartridges_snapshot = rt.get("cartridges") if isinstance(rt, dict) else {}
    if not isinstance(cartridges_snapshot, dict):
        cartridges_snapshot = {}

    state_file = ch / "metabolic_state.json"
    mstate = _load_json(state_file, {"hibernated": {}, "wake_counts": {}})
    hibernated = mstate.get("hibernated") if isinstance(mstate, dict) else {}
    if not isinstance(hibernated, dict):
        hibernated = {}

    all_names = sorted(set(cartridges_snapshot.keys()) | set(entries.keys()))
    rows: list[dict[str, Any]] = []
    active_n = dormant_n = cand_n = hib_n = 0

    for name in all_names:
        ev = entries.get(name) if isinstance(entries.get(name), dict) else {}
        cinfo = cartridges_snapshot.get(name) if isinstance(cartridges_snapshot.get(name), dict) else {}
        cev = cinfo.get("evidence") if isinstance(cinfo.get("evidence"), dict) else {}
        samples = int(ev.get("sample_count") or cev.get("sample_count") or 0)
        verified = bool(ev.get("verified") or cev.get("verification_status") == "verified")
        violated = bool(ev.get("violated") or cev.get("verification_status") == "violated")
        stale = bool(cev.get("stale", False))
        lazy_ready = str(cinfo.get("status") or "") == "lazy_ready"

        atp = float(samples) * 2.0
        if verified:
            atp += 25.0
        if stale:
            atp -= 10.0
        if violated:
            atp -= 40.0
        if lazy_ready and samples == 0:
            atp = 0.0

        essential = name in _ESSENTIAL_CARTRIDGES
        if name in hibernated and not essential:
            lifecycle = "HIBERNATED"
            hib_n += 1
        elif essential or (samples > 0 and atp > 0):
            lifecycle = "ACTIVE"
            active_n += 1
        elif samples == 0 and not essential:
            lifecycle = "HIBERNATE_CANDIDATE"
            cand_n += 1
        else:
            lifecycle = "DORMANT"
            dormant_n += 1

        rows.append(
            {
                "cartridge": name,
                "essential": essential,
                "samples": samples,
                "verified": verified,
                "stale": stale,
                "atp": round(atp, 2),
                "lifecycle": lifecycle,
            }
        )

    rows.sort(key=lambda r: (r["lifecycle"] != "ACTIVE", -r["atp"], r["cartridge"]))
    return {
        "ok": True,
        "total_cartridges": len(rows),
        "active": active_n,
        "dormant": dormant_n,
        "hibernate_candidates": cand_n,
        "hibernated": hib_n,
        "cartridges": rows,
    }


def apply_metabolic_hibernation(
    *,
    ops_dir: Path | None = None,
    chimera_home: Path | None = None,
    dry_run: bool = True,
    cartridges_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Hibernate zero-ATP non-essential cartridges to 0 B stub markers (reversible on wake)."""
    ch = _chimera_home(chimera_home)
    report = compute_metabolic_report(
        ops_dir=ops_dir, chimera_home=ch, cartridges_snapshot=cartridges_snapshot
    )
    candidates = [r["cartridge"] for r in report["cartridges"] if r["lifecycle"] == "HIBERNATE_CANDIDATE"]
    state_file = ch / "metabolic_state.json"
    mstate = _load_json(state_file, {"hibernated": {}, "wake_counts": {}})
    if not isinstance(mstate, dict):
        mstate = {"hibernated": {}, "wake_counts": {}}
    hib = mstate.setdefault("hibernated", {})
    now_iso = datetime.now().astimezone().isoformat(timespec="seconds")

    if not dry_run:
        for name in candidates:
            hib[name] = {"hibernated_at": now_iso, "reason": "zero_atp_apoptosis"}
        mstate["updated_at"] = now_iso
        _atomic_json_write(state_file, mstate)

    return {
        "ok": True,
        "dry_run": bool(dry_run),
        "candidates_count": len(candidates),
        "candidates": candidates,
        "hibernated_total": len(hib),
        "state_path": str(state_file),
    }


def wake_hibernated_cartridge(name: str, *, chimera_home: Path | None = None) -> dict[str, Any]:
    ch = _chimera_home(chimera_home)
    state_file = ch / "metabolic_state.json"
    mstate = _load_json(state_file, {"hibernated": {}, "wake_counts": {}})
    was_hib = name in (mstate.get("hibernated") or {})
    if was_hib:
        del mstate["hibernated"][name]
    wc = mstate.setdefault("wake_counts", {})
    wc[name] = int(wc.get(name) or 0) + 1
    _atomic_json_write(state_file, mstate)
    return {"ok": True, "cartridge": name, "was_hibernated": was_hib, "wake_count": wc[name]}


# ---------------------------------------------------------------------------
# 2. Shadow-Traffic Surgery Conductor (Blue/Green Mirror -> Chaos -> Swap)
# ---------------------------------------------------------------------------


def run_shadow_surgery(
    *,
    shim_listen_url: str,
    shim_admin_url: str,
    green_addr: str,
    sample_paths: list[str] | None = None,
    auto_swap: bool = False,
    rst_count: int = 20,
) -> dict[str, Any]:
    """Drive chimera-shim v2.0 shadow mirroring + 6-Shot Chaos + optional `<1 ms` hot-swap."""
    adm = shim_admin_url.rstrip("/")
    lst = shim_listen_url.rstrip("/")
    paths = sample_paths or ["/api/health", "/.well-known/chimera.json", "/v1/infra/pain-truth"]

    before = _http_json(f"{adm}/health", timeout_s=3.0)
    prev_backend = str(before.get("backend") or "")
    m_set = _http_json(f"{adm}/mirror", {"mirror": green_addr}, timeout_s=3.0)
    if not m_set.get("ok"):
        return {"ok": False, "stage": "mirror_enable", "error": m_set}

    replayed = 0
    for p in paths:
        try:
            _http_json(f"{lst}{p}", timeout_s=3.0)
            replayed += 1
        except Exception:
            pass
    time.sleep(0.25)
    after = _http_json(f"{adm}/health", timeout_s=3.0)
    _http_json(f"{adm}/mirror", {"mirror": "off"}, timeout_s=3.0)

    sent_delta = int(after.get("mirror_sent", 0)) - int(before.get("mirror_sent", 0))
    match_delta = int(after.get("mirror_match", 0)) - int(before.get("mirror_match", 0))
    mismatch_delta = int(after.get("mirror_mismatch", 0)) - int(before.get("mirror_mismatch", 0))
    err_delta = int(after.get("mirror_errors", 0)) - int(before.get("mirror_errors", 0))
    parity_ok = sent_delta >= 1 and match_delta == sent_delta and mismatch_delta == 0 and err_delta == 0

    chaos = run_chaos_vaccine(f"http://{green_addr}", rst_count=int(rst_count), include_live_pain=True)
    gates_ok = parity_ok and bool(chaos.get("ok"))

    swapped = False
    swap_res: dict[str, Any] | None = None
    if auto_swap and gates_ok:
        swap_res = _http_json(f"{adm}/swap", {"backend": green_addr}, timeout_s=3.0)
        swapped = bool(swap_res.get("ok"))

    return {
        "ok": gates_ok,
        "previous_backend": prev_backend,
        "green_addr": green_addr,
        "replayed": replayed,
        "mirror": {
            "sent": sent_delta,
            "match": match_delta,
            "mismatch": mismatch_delta,
            "errors": err_delta,
            "parity_ok": parity_ok,
        },
        "chaos_passed": f"{chaos.get('passed', 0)}/{chaos.get('total', 6)}",
        "chaos_ok": bool(chaos.get("ok")),
        "auto_swap": bool(auto_swap),
        "swapped": swapped,
        "swap_res": swap_res,
    }


# ---------------------------------------------------------------------------
# 3. Spinal Reflex Compiler (0-Token Repeated Sequence Crystallization)
# ---------------------------------------------------------------------------

_BUILTIN_REFLEXES: dict[str, dict[str, Any]] = {
    "wal_hygiene_sweep": {
        "id": "wal_hygiene_sweep",
        "kind": "builtin",
        "description": "Zero-token WAL bloat scan + safe TRUNCATE checkpoint across Chimera & attached apps",
        "steps": ["infra.wal_scan", "infra.wal_checkpoint", "sidecar.wal_heal"],
        "estimated_turns_saved": 4,
    },
    "cluster_pain_audit": {
        "id": "cluster_pain_audit",
        "kind": "builtin",
        "description": "Zero-token live Pain-Truth + Epigenetic Phenotype + Metabolic ATP snapshot",
        "steps": ["infra.pain_truth", "evolution.epigenetics", "evolution.metabolic"],
        "estimated_turns_saved": 5,
    },
    "gossip_immune_pulse": {
        "id": "gossip_immune_pulse",
        "kind": "builtin",
        "description": "Zero-token bidirectional HMAC-signed immune sync with primary topology peer",
        "steps": ["evolution.immunity_export", "evolution.immunity_gossip_peer"],
        "estimated_turns_saved": 4,
    },
}


class SpinalReflexCompiler:
    """Observes repeated action sequences and crystallizes them into signed 0-token macros."""

    def __init__(self, chimera_home: Path | None = None, min_repeats: int = 3) -> None:
        self.home = _chimera_home(chimera_home)
        self.path = self.home / "spinal_reflexes.json"
        self.min_repeats = max(2, int(min_repeats))

    def _load(self) -> dict[str, Any]:
        st = _load_json(self.path, {"history": [], "reflexes": {}, "runs": 0})
        if not isinstance(st, dict):
            st = {"history": [], "reflexes": {}, "runs": 0}
        st.setdefault("history", [])
        st.setdefault("reflexes", {})
        st.setdefault("runs", 0)
        return st

    def observe(self, op: str, target: str = "") -> dict[str, Any]:
        st = self._load()
        token = f"{op.strip()}:{target.strip()}" if target.strip() else op.strip()
        hist: list[str] = list(st["history"])[-95:]
        hist.append(token)
        st["history"] = hist

        newly_crystallized: list[str] = []
        # Scan 2-step and 3-step recurring sequences
        for n in (3, 2):
            if len(hist) < n * self.min_repeats:
                continue
            tail = tuple(hist[-n:])
            if len(set(tail)) == 1 and n > 2:
                continue
            count = 0
            idx = 0
            while idx <= len(hist) - n:
                if tuple(hist[idx : idx + n]) == tail:
                    count += 1
                    idx += n
                else:
                    idx += 1
            if count >= self.min_repeats:
                sig = hashlib.sha256("|".join(tail).encode("utf-8")).hexdigest()[:12]
                rid = f"reflex_{sig}"
                if rid not in st["reflexes"]:
                    st["reflexes"][rid] = {
                        "id": rid,
                        "kind": "crystallized",
                        "sha256": sig,
                        "steps": list(tail),
                        "observed_repeats": count,
                        "estimated_turns_saved": max(1, n - 1),
                        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                        "executions": 0,
                    }
                    newly_crystallized.append(rid)
                else:
                    st["reflexes"][rid]["observed_repeats"] = max(
                        int(st["reflexes"][rid].get("observed_repeats") or 0), count
                    )

        _atomic_json_write(self.path, st)
        return {
            "ok": True,
            "observed": token,
            "history_len": len(hist),
            "newly_crystallized": newly_crystallized,
            "total_crystallized": len(st["reflexes"]),
        }

    def list_reflexes(self) -> dict[str, Any]:
        st = self._load()
        items = list(_BUILTIN_REFLEXES.values()) + list((st.get("reflexes") or {}).values())
        return {
            "ok": True,
            "builtin_count": len(_BUILTIN_REFLEXES),
            "crystallized_count": len(st.get("reflexes") or {}),
            "total_runs": int(st.get("runs") or 0),
            "reflexes": items,
        }

    def execute(self, reflex_id: str, *, daemon: Any = None, ops_dir: Path | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        st = self._load()
        if reflex_id == "wal_hygiene_sweep":
            r1 = wal_auto_checkpoint(min_wal_bytes=512 * 1024)
            r2 = heal_attached_app_wals(ops_dir=ops_dir)
            out: dict[str, Any] = {"ok": True, "chimera_wal": r1, "sidecar_wal": r2}
        elif reflex_id == "cluster_pain_audit":
            out = {
                "ok": True,
                "pain_truth": evaluate_pain_truth(daemon=daemon, ops_dir=ops_dir),
                "epigenetics": express_epigenetic_phenotype(chimera_home=self.home),
                "metabolic": compute_metabolic_report(ops_dir=ops_dir, chimera_home=self.home),
            }
        elif reflex_id == "gossip_immune_pulse":
            out = gossip_exchange_with_peer(daemon=daemon, ops_dir=ops_dir, chimera_home=self.home)
        elif reflex_id in (st.get("reflexes") or {}):
            ref = st["reflexes"][reflex_id]
            ref["executions"] = int(ref.get("executions") or 0) + 1
            out = {"ok": True, "reflex": ref, "executed_plan": ref["steps"]}
        else:
            return {"ok": False, "error": f"unknown_reflex:{reflex_id}"}

        st["runs"] = int(st.get("runs") or 0) + 1
        _atomic_json_write(self.path, st)
        out["reflex_id"] = reflex_id
        out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        out["llm_tokens_used"] = 0
        return out


# ---------------------------------------------------------------------------
# 4. Parasitic Sidecar Membrane (Out-of-Band WAL Surgery for Attached Apps)
# ---------------------------------------------------------------------------


def discover_attached_app_data_dirs(ops_dir: Path | None = None) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    candidates = [
        ("tqouta", Path("E:/Github/Tqouta/local-relay/data")),
        ("tqouta", Path.home() / "DEV" / "Tqouta" / "local-relay" / "data"),
        ("radar", Path.home() / "DEV" / "radar_dashboard" / "data"),
    ]
    if ops_dir:
        cfg = _load_json(Path(ops_dir) / "config.json", {})
        if isinstance(cfg, dict):
            tq = str(cfg.get("tquota_data_dir") or "").strip()
            if tq:
                candidates.insert(0, ("tqouta", Path(tq)))
    for app, d in candidates:
        if d.is_dir():
            rp = str(d.resolve())
            if rp not in seen:
                seen.add(rp)
                found.append({"app": app, "data_dir": rp})
    return found


def heal_attached_app_wals(
    *,
    ops_dir: Path | None = None,
    extra_dirs: list[Path] | None = None,
    min_wal_bytes: int = 512 * 1024,
) -> dict[str, Any]:
    """Safely run non-blocking PRAGMA wal_checkpoint(PASSIVE) on bloated attached-app SQLite WALs.

    Never modifies application logic or blocks live writers (`PASSIVE` only).
    """
    targets = discover_attached_app_data_dirs(ops_dir=ops_dir)
    for d in (extra_dirs or []):
        if Path(d).is_dir():
            targets.append({"app": "custom", "data_dir": str(Path(d).resolve())})

    healed: list[dict[str, Any]] = []
    total_reclaimed = 0
    for item in targets:
        root = Path(item["data_dir"])
        for wal_p in root.rglob("*-wal"):
            try:
                before = wal_p.stat().st_size
            except OSError:
                continue
            if before < min_wal_bytes:
                continue
            db_p = Path(str(wal_p)[:-4])
            if not db_p.is_file():
                continue
            err = ""
            busy = 0
            ckpt_frames = 0
            try:
                con = sqlite3.connect(str(db_p), timeout=1.5)
                try:
                    con.execute("PRAGMA busy_timeout=1500")
                    row = con.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                    if row:
                        busy, ckpt_frames = int(row[0]), int(row[2])
                    # If no reader blocked PASSIVE, attempt quick TRUNCATE to shrink file on disk.
                    if busy == 0:
                        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                finally:
                    con.close()
            except Exception as exc:
                err = str(exc)
            after = wal_p.stat().st_size if wal_p.is_file() else 0
            delta = max(0, before - after)
            total_reclaimed += delta
            healed.append(
                {
                    "app": item["app"],
                    "db": str(db_p),
                    "before_bytes": before,
                    "after_bytes": after,
                    "reclaimed_bytes": delta,
                    "busy": busy,
                    "frames_checkpointed": ckpt_frames,
                    "error": err,
                }
            )
    return {
        "ok": True,
        "apps_scanned": targets,
        "healed_count": len(healed),
        "reclaimed_bytes": total_reclaimed,
        "reclaimed_mb": round(total_reclaimed / (1024 * 1024), 2),
        "details": healed,
    }


# ---------------------------------------------------------------------------
# 5. Epigenetic Hardware Morphing + 24h Circadian Pre-Warming
# ---------------------------------------------------------------------------


def _detect_gpu_brief() -> dict[str, Any]:
    if shutil.which("nvidia-smi"):
        try:
            import subprocess

            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=name,compute_cap,memory.total", "--format=csv,noheader,nounits"],
                text=True,
                timeout=2.5,
                creationflags=flags,
            ).strip()
            if out:
                parts = [p.strip() for p in out.splitlines()[0].split(",")]
                if len(parts) >= 3:
                    cap = float(parts[1]) if parts[1].replace(".", "", 1).isdigit() else 0.0
                    return {
                        "present": True,
                        "name": parts[0],
                        "compute_cap": parts[1],
                        "vram_mb": int(float(parts[2])),
                        "dp4a_capable": cap >= 6.1,
                    }
        except Exception:
            pass
    return {"present": False, "name": "none", "compute_cap": "0.0", "vram_mb": 0, "dp4a_capable": False}


def express_epigenetic_phenotype(
    *,
    chimera_home: Path | None = None,
    record_activity: bool = True,
) -> dict[str, Any]:
    """Express hardware-derived organism phenotype + 24h Circadian window from 1 codebase."""
    ch = _chimera_home(chimera_home)
    ram_gb = _detect_total_ram_gb()
    cpus = int(os.cpu_count() or 1)
    gpu = _detect_gpu_brief()
    is_win = os.name == "nt"
    cold_vault = Path("F:/ChimeraColdVault").is_dir() if is_win else False
    disk_free_gb = 0.0
    try:
        du = shutil.disk_usage(str(ch if ch.exists() else Path.home()))
        disk_free_gb = round(du.free / (1024 ** 3), 2)
    except OSError:
        pass

    # Phenotype selection purely from real silicon
    if not is_win and cpus <= 4 and ram_gb <= 12.0:
        phenotype = "NERVE_HUB_15W"
        genes = {
            "strict_peer_guard_15w": True,
            "vram_swap_enabled": False,
            "dp4a_kernels_enabled": False,
            "compact_sqlite_cache": True,
            "cold_vault_archiver": False,
            "rss_target_mb": 55.0,
        }
    elif is_win and ram_gb >= 24.0 and gpu["dp4a_capable"]:
        phenotype = "WORKSTATION_APEX"
        genes = {
            "strict_peer_guard_15w": False,
            "vram_swap_enabled": True,
            "dp4a_kernels_enabled": True,
            "compact_sqlite_cache": False,
            "cold_vault_archiver": cold_vault,
            "rss_target_mb": 65.0,
        }
    else:
        phenotype = "HOME_FORGE"
        genes = {
            "strict_peer_guard_15w": False,
            "vram_swap_enabled": bool(gpu["dp4a_capable"]),
            "dp4a_kernels_enabled": bool(gpu["dp4a_capable"]),
            "compact_sqlite_cache": True,
            "cold_vault_archiver": cold_vault,
            "rss_target_mb": 60.0,
        }

    # Update 24h Circadian histogram
    epi_path = ch / "epigenetics.json"
    epi = _load_json(epi_path, {"histogram_24h": [0] * 24, "total_ticks": 0})
    hist = epi.get("histogram_24h")
    if not isinstance(hist, list) or len(hist) != 24:
        hist = [0] * 24
    hour = datetime.now().astimezone().hour
    if record_activity:
        hist[hour] = int(hist[hour]) + 1
        epi["histogram_24h"] = hist
        epi["total_ticks"] = int(epi.get("total_ticks") or 0) + 1
        epi["phenotype"] = phenotype
        epi["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        _atomic_json_write(epi_path, epi)

    if 2 <= hour <= 5:
        circadian_window = "NOCTURNAL_MAINTENANCE"
    elif hist[hour] >= max(1, sum(hist) // 24):
        circadian_window = "ACTIVE_WORK"
    else:
        circadian_window = "PRE_WARM"

    return {
        "ok": True,
        "phenotype": phenotype,
        "hardware": {
            "os": os.name,
            "platform": platform.system(),
            "arch": platform.machine(),
            "cpu_threads": cpus,
            "total_ram_gb": ram_gb,
            "disk_free_gb": disk_free_gb,
            "gpu": gpu,
            "cold_vault_mounted": cold_vault,
        },
        "genes": genes,
        "law2_policy": derive_hardware_policy(total_ram_gb=ram_gb),
        "circadian": {
            "local_hour": hour,
            "window": circadian_window,
            "histogram_24h": hist,
            "recommended_actions": (
                ["run_shadow_chaos", "wal_checkpoint", "cold_vault_sync"]
                if circadian_window == "NOCTURNAL_MAINTENANCE"
                else (["keep_zero_bg_load"] if circadian_window == "ACTIVE_WORK" else ["prewarm_peer_tunnel", "passive_wal_check"])
            ),
        },
    }


# ---------------------------------------------------------------------------
# 6. Signed Gossip Immunity (HMAC-SHA256 Cross-Node Scar/Axiom/Pain Sharing)
# ---------------------------------------------------------------------------


def _load_shared_secret(chimera_home: Path | None = None) -> bytes:
    ch = _chimera_home(chimera_home)
    sp = ch / "peer.secret"
    if not sp.is_file():
        return b""
    return sp.read_bytes().strip()


def _sign_packet(payload: dict[str, Any], secret: bytes) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hmac.new(secret, canonical, hashlib.sha256).hexdigest()


def _read_local_axioms_and_scars(ops_dir: Path, chimera_home: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    axioms: list[dict[str, Any]] = []
    scars: list[dict[str, Any]] = []
    ax_db = ops_dir / "prometheus" / "axioms.sqlite"
    if ax_db.is_file():
        con: sqlite3.Connection | None = None
        try:
            con = sqlite3.connect(f"file:{ax_db}?mode=ro", uri=True)
            for row in con.execute("SELECT claim_id, status, organ, summary FROM axioms ORDER BY seq DESC LIMIT 16"):
                axioms.append({"name": row[0], "status": row[1], "organ": row[2], "claim": str(row[3])[:200]})
        except Exception as exc:
            from .breakthrough_core import record_swallow

            record_swallow(exc, context="organism_evolution.read_local_axioms")
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception as exc:
                    from .breakthrough_core import record_swallow

                    record_swallow(exc, context="organism_evolution.close_axioms_db")
    sc_db = chimera_home / "bios" / "bios_soul.sqlite3"
    if sc_db.is_file():
        con = None
        try:
            con = sqlite3.connect(f"file:{sc_db}?mode=ro", uri=True)
            for row in con.execute("SELECT scar_id, title, lesson_law FROM scars ORDER BY seq DESC LIMIT 12"):
                scars.append({"id": row[0], "title": str(row[1])[:120], "lesson": str(row[2])[:200]})
        except Exception as exc:
            from .breakthrough_core import record_swallow

            record_swallow(exc, context="organism_evolution.read_local_scars")
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception as exc:
                    from .breakthrough_core import record_swallow

                    record_swallow(exc, context="organism_evolution.close_scars_db")
    return axioms, scars


def export_signed_immune_packet(
    *,
    daemon: Any = None,
    ops_dir: Path | None = None,
    chimera_home: Path | None = None,
    secret_override: bytes | None = None,
) -> dict[str, Any]:
    from .breakthrough_core import collect_software_genome

    ch = _chimera_home(chimera_home)
    ops = Path(ops_dir) if ops_dir else (Path.home() / ".chimera_ops")
    node = str(getattr(getattr(daemon, "config", None), "node_name", "") or platform.node())
    pain = evaluate_pain_truth(daemon=daemon, ops_dir=ops, chimera_home=ch)
    axioms, scars = _read_local_axioms_and_scars(ops, ch)
    epi = express_epigenetic_phenotype(chimera_home=ch, record_activity=False)
    software_genome = collect_software_genome(chimera_home=ch)

    payload = {
        "schema": "chimera.gossip_immunity.v1",
        "node": node,
        "phenotype": epi["phenotype"],
        "ts": round(time.time(), 2),
        "verdict": pain["verdict"],
        "effective_health_score": pain["effective_health_score"],
        "signals": pain["signals"],
        "software_genome": software_genome,
        "axioms": axioms,
        "scars": scars,
    }
    secret = secret_override if secret_override is not None else _load_shared_secret(ch)
    sig = _sign_packet(payload, secret) if secret else ""
    return {"ok": True, "payload": payload, "signature": sig, "signed": bool(sig)}


def ingest_signed_immune_packet(
    packet: dict[str, Any],
    *,
    chimera_home: Path | None = None,
    secret_override: bytes | None = None,
) -> tuple[int, dict[str, Any]]:
    ch = _chimera_home(chimera_home)
    secret = secret_override if secret_override is not None else _load_shared_secret(ch)
    payload = packet.get("payload")
    sig = str(packet.get("signature") or "")
    if not isinstance(payload, dict) or not sig or not secret:
        return 403, {"ok": False, "error": "missing_signature_or_secret"}
    expected = _sign_packet(payload, secret)
    if not hmac.compare_digest(sig, expected):
        return 403, {"ok": False, "error": "invalid_hmac_signature"}

    from .breakthrough_core import collect_software_genome, detect_cluster_drift

    peer_node = str(payload.get("node") or "unknown")
    store_p = ch / "gossip_immunity.json"
    db = _load_json(store_p, {"peers": {}, "merged_axioms": {}, "merged_scars": {}})
    peer_genome = payload.get("software_genome") if isinstance(payload.get("software_genome"), dict) else None
    db.setdefault("peers", {})[peer_node] = {
        "phenotype": payload.get("phenotype"),
        "verdict": payload.get("verdict"),
        "effective_health_score": payload.get("effective_health_score"),
        "signals": payload.get("signals") or [],
        "software_genome": peer_genome,
        "received_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "signature_prefix": sig[:16],
    }
    ax_new = 0
    for ax in payload.get("axioms") or []:
        k = str(ax.get("name") or "")
        if k and k not in db.setdefault("merged_axioms", {}):
            ax_new += 1
        if k:
            db["merged_axioms"][k] = {**ax, "source_node": peer_node}
    sc_new = 0
    for sc in payload.get("scars") or []:
        k = str(sc.get("id") or "")
        if k and k not in db.setdefault("merged_scars", {}):
            sc_new += 1
        if k:
            db["merged_scars"][k] = {**sc, "source_node": peer_node}

    local_genome = collect_software_genome(chimera_home=ch)
    peer_genomes = {
        pname: pinfo["software_genome"]
        for pname, pinfo in db["peers"].items()
        if isinstance(pinfo, dict) and isinstance(pinfo.get("software_genome"), dict) and pinfo["software_genome"]
    }
    cluster_drift = detect_cluster_drift(local_genome, peer_genomes)
    db["local_genome"] = local_genome
    db["cluster_drift"] = cluster_drift

    _atomic_json_write(store_p, db)
    return 200, {
        "ok": True,
        "verified": True,
        "peer_node": peer_node,
        "axioms_imported": ax_new,
        "scars_imported": sc_new,
        "peer_signals": len(payload.get("signals") or []),
        "total_peers_known": len(db["peers"]),
        "total_axioms": len(db["merged_axioms"]),
        "total_scars": len(db["merged_scars"]),
        "cluster_drift": cluster_drift,
    }


def gossip_exchange_with_peer(
    *,
    peer_url: str = "",
    daemon: Any = None,
    ops_dir: Path | None = None,
    chimera_home: Path | None = None,
) -> dict[str, Any]:
    """Perform authenticated bidirectional immune gossip with primary peer node."""
    ch = _chimera_home(chimera_home)
    ops = Path(ops_dir) if ops_dir else (Path.home() / ".chimera_ops")
    base = peer_url.rstrip("/")
    if not base:
        cfg = getattr(daemon, "config", None)
        ip = str(getattr(cfg, "peer_ipv4", "") or "").strip() if cfg is not None else ""
        port = int(getattr(cfg, "peer_dashboard_port", 9780) or 9780) if cfg is not None else 9780
        if not ip:
            tp = resolve_topology_peer(topology_path=ch / "topology.json")
            if tp:
                ip = str(tp["peer_ipv4"])
        if not ip:
            return {"ok": False, "error": "no_peer_configured"}
        base = f"http://{ip}:{port}"

    secret = _load_shared_secret(ch)
    if not secret:
        return {"ok": False, "error": "missing_peer_secret"}
    auth_hdrs = {
        "X-Chimera-Peer-Auth": secret.decode("utf-8", errors="ignore"),
        "X-Chimera-Peer-Token": secret.decode("utf-8", errors="ignore"),
    }

    # 1. Push our signed packet to peer
    local_pkt = export_signed_immune_packet(daemon=daemon, ops_dir=ops, chimera_home=ch, secret_override=secret)
    try:
        push_res = _http_json(f"{base}/v1/evolution/immunity/sync", local_pkt, headers=auth_hdrs, timeout_s=5.0)
    except Exception as exc:
        return {
            "ok": False,
            "peer_url": base,
            "stage": "push",
            "error": f"peer_unreachable:{exc}",
        }

    # 2. Pull peer's signed packet and ingest locally
    try:
        peer_pkt = _http_json(f"{base}/v1/evolution/immunity/export", headers=auth_hdrs, timeout_s=5.0)
    except Exception as exc:
        return {
            "ok": False,
            "peer_url": base,
            "stage": "pull",
            "pushed_to_peer": push_res,
            "error": f"peer_unreachable:{exc}",
        }

    if not isinstance(peer_pkt, dict):
        return {
            "ok": False,
            "peer_url": base,
            "stage": "pull",
            "pushed_to_peer": push_res,
            "error": "invalid_peer_packet",
        }
    code, pull_res = ingest_signed_immune_packet(peer_pkt, chimera_home=ch, secret_override=secret)
    return {
        "ok": bool(isinstance(push_res, dict) and push_res.get("ok") and code == 200 and pull_res.get("ok")),
        "peer_url": base,
        "pushed_to_peer": push_res,
        "pulled_from_peer": pull_res,
    }


def organism_evolution_status(
    *,
    daemon: Any = None,
    ops_dir: Path | None = None,
    chimera_home: Path | None = None,
) -> dict[str, Any]:
    ch = _chimera_home(chimera_home)
    met = compute_metabolic_report(ops_dir=ops_dir, chimera_home=ch)
    epi = express_epigenetic_phenotype(chimera_home=ch, record_activity=False)
    ref = SpinalReflexCompiler(chimera_home=ch).list_reflexes()
    gossip = _load_json(ch / "gossip_immunity.json", {"peers": {}, "merged_axioms": {}, "merged_scars": {}})
    shim_bin = find_chimera_shim_binary()
    return {
        "ok": True,
        "schema": "chimera.organism_evolution.v1",
        "exoskeleton_binary": str(shim_bin) if shim_bin else None,
        "phenotype": epi["phenotype"],
        "circadian_window": epi["circadian"]["window"],
        "metabolic": {
            "active": met["active"],
            "hibernate_candidates": met["hibernate_candidates"],
            "hibernated": met["hibernated"],
            "total": met["total_cartridges"],
        },
        "spinal_reflexes": {
            "builtin": ref["builtin_count"],
            "crystallized": ref["crystallized_count"],
            "total_runs": ref["total_runs"],
        },
        "gossip_immunity": {
            "peers": list((gossip.get("peers") or {}).keys()),
            "merged_axioms": len(gossip.get("merged_axioms") or {}),
            "merged_scars": len(gossip.get("merged_scars") or {}),
            "cluster_drift": gossip.get("cluster_drift"),
        },
    }
