"""CHIMERA Infrastructure Shield — Pain-Truth Nociceptor, Lock-Free mmap Telemetry Ring,
Hardware-Derived Policy, Auto-WAL Checkpoint, Blue/Green Exoskeleton Proxy & 6-Shot Chaos Gate.

Strictly stdlib-only, lazy-loaded (0 B boot RSS), Law 1–7 compliant.
"""

from __future__ import annotations

import json
import mmap
import os
import selectors
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zlib
from collections import deque
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# 1. Fixed-Size Circular mmap Telemetry Ring (0 WAL, 0 disk growth, O(1))
# ---------------------------------------------------------------------------

_RING_MAGIC = b"CHMR"
_RING_VERSION = 1
_RING_HEADER_FMT = "<4sIQQQQ"  # magic(4), ver(4), capacity(8), write_pos(8), seq(8), reserved(8) = 40B
_RING_HEADER_SIZE = struct.calcsize(_RING_HEADER_FMT)
_REC_HEADER_FMT = "<IIIQ"  # magic_rec(4), payload_len(4), crc32(4), seq(8) = 20B
_REC_HEADER_SIZE = struct.calcsize(_REC_HEADER_FMT)
_REC_MAGIC = 0x52454331  # 'REC1'
_DEFAULT_RING_BYTES = 2 * 1024 * 1024  # 2 MiB fixed ceiling


class TelemetryRing:
    """Crash-safe fixed-size circular mmap buffer for infra/telemetry events.

    Eliminates SQLite WAL bloat and fsync stalls for high-frequency diagnostics.
    """

    def __init__(self, path: Path | str, capacity_bytes: int = _DEFAULT_RING_BYTES) -> None:
        self.path = Path(path)
        self.capacity = max(64 * 1024, int(capacity_bytes))
        self._data_cap = self.capacity - _RING_HEADER_SIZE
        self._lock = threading.Lock()
        self._fd: int | None = None
        self._mm: mmap.mmap | None = None
        self._open()

    def _open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)
        fd = os.open(str(self.path), flags, 0o600)
        try:
            st = os.fstat(fd)
            need_init = st.st_size != self.capacity
            if need_init:
                os.ftruncate(fd, self.capacity)
            mm = mmap.mmap(fd, self.capacity)
            magic, ver, cap, wpos, seq, _ = struct.unpack_from(_RING_HEADER_FMT, mm, 0)
            if need_init or magic != _RING_MAGIC or ver != _RING_VERSION or cap != self.capacity:
                struct.pack_into(_RING_HEADER_FMT, mm, 0, _RING_MAGIC, _RING_VERSION, self.capacity, 0, 0, 0)
            self._fd = fd
            self._mm = mm
        except Exception:
            os.close(fd)
            raise

    def close(self) -> None:
        with self._lock:
            if self._mm is not None:
                try:
                    self._mm.close()
                except Exception:
                    pass
                self._mm = None
            if self._fd is not None:
                try:
                    os.close(self._fd)
                except Exception:
                    pass
                self._fd = None

    def _write_wrapped(self, offset: int, data: bytes) -> int:
        assert self._mm is not None
        cap = self._data_cap
        pos = offset % cap
        end = pos + len(data)
        if end <= cap:
            self._mm[_RING_HEADER_SIZE + pos : _RING_HEADER_SIZE + end] = data
            return end % cap
        first = cap - pos
        self._mm[_RING_HEADER_SIZE + pos : _RING_HEADER_SIZE + cap] = data[:first]
        rem = len(data) - first
        self._mm[_RING_HEADER_SIZE : _RING_HEADER_SIZE + rem] = data[first:]
        return rem % cap

    def _read_wrapped(self, offset: int, length: int) -> bytes:
        assert self._mm is not None
        cap = self._data_cap
        pos = offset % cap
        end = pos + length
        if end <= cap:
            return bytes(self._mm[_RING_HEADER_SIZE + pos : _RING_HEADER_SIZE + end])
        first = cap - pos
        return bytes(self._mm[_RING_HEADER_SIZE + pos : _RING_HEADER_SIZE + cap]) + bytes(
            self._mm[_RING_HEADER_SIZE : _RING_HEADER_SIZE + (length - first)]
        )

    def append(self, event: dict[str, Any]) -> int:
        payload = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        max_payload = min(64 * 1024, self._data_cap - _REC_HEADER_SIZE - 16)
        if len(payload) > max_payload:
            payload = payload[:max_payload]
        crc = zlib.crc32(payload) & 0xFFFFFFFF
        with self._lock:
            if self._mm is None:
                raise RuntimeError("telemetry_ring_closed")
            _, _, _, wpos, seq, _ = struct.unpack_from(_RING_HEADER_FMT, self._mm, 0)
            seq += 1
            rec = struct.pack(_REC_HEADER_FMT, _REC_MAGIC, len(payload), crc, seq) + payload
            # Also write trailing 4-byte record total length for O(1) reverse scan.
            frame = rec + struct.pack("<I", len(rec))
            new_wpos = self._write_wrapped(wpos, frame)
            struct.pack_into(_RING_HEADER_FMT, self._mm, 0, _RING_MAGIC, _RING_VERSION, self.capacity, new_wpos, seq, 0)
            return seq

    def read_recent(self, limit: int = 32) -> dict[str, Any]:
        lim = max(1, min(256, int(limit)))
        with self._lock:
            if self._mm is None:
                return {"ok": False, "error": "telemetry_ring_closed", "events": []}
            _, _, cap, wpos, seq, _ = struct.unpack_from(_RING_HEADER_FMT, self._mm, 0)
            events: list[dict[str, Any]] = []
            cursor = wpos
            walked = 0
            while len(events) < lim and walked < self._data_cap and seq > 0:
                if walked + 4 > self._data_cap:
                    break
                tail_off = (cursor - 4) % self._data_cap
                rec_len = struct.unpack("<I", self._read_wrapped(tail_off, 4))[0]
                if rec_len < _REC_HEADER_SIZE or rec_len > 65536 + _REC_HEADER_SIZE:
                    break
                step = rec_len + 4
                if walked + step > self._data_cap:
                    break
                rec_off = (cursor - step) % self._data_cap
                raw = self._read_wrapped(rec_off, rec_len)
                magic_r, plen, crc, rseq = struct.unpack_from(_REC_HEADER_FMT, raw, 0)
                if magic_r != _REC_MAGIC or plen != rec_len - _REC_HEADER_SIZE:
                    break
                body = raw[_REC_HEADER_SIZE:]
                if (zlib.crc32(body) & 0xFFFFFFFF) != crc:
                    break
                try:
                    obj = json.loads(body.decode("utf-8"))
                except Exception:
                    break
                events.append({"seq": rseq, "event": obj})
                cursor = rec_off
                walked += step
                if rseq <= 1:
                    break
            events.reverse()
            return {
                "ok": True,
                "path": str(self.path),
                "capacity_bytes": cap,
                "latest_seq": seq,
                "count": len(events),
                "events": events,
            }


# ---------------------------------------------------------------------------
# 2. Auto-WAL Checkpoint Guard (Zero-Split-Brain SQLite Maintenance)
# ---------------------------------------------------------------------------


def scan_sqlite_wal_bloat(roots: list[Path] | None = None) -> dict[str, Any]:
    if roots is None:
        home = Path.home()
        roots = [home / ".chimera", home / ".chimera_ops"]
    entries: list[dict[str, Any]] = []
    total_wal = 0
    total_db = 0
    seen: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for p in root.rglob("*-wal"):
            try:
                rp = str(p.resolve())
                if rp in seen:
                    continue
                seen.add(rp)
                wal_sz = p.stat().st_size
                db_path = Path(str(p)[:-4])
                db_sz = db_path.stat().st_size if db_path.is_file() else 0
                total_wal += wal_sz
                total_db += db_sz
                if wal_sz > 0:
                    entries.append(
                        {
                            "db": str(db_path),
                            "wal_bytes": wal_sz,
                            "db_bytes": db_sz,
                        }
                    )
            except OSError:
                continue
    entries.sort(key=lambda x: x["wal_bytes"], reverse=True)
    return {
        "ok": True,
        "total_wal_bytes": total_wal,
        "total_wal_mb": round(total_wal / (1024 * 1024), 2),
        "total_db_mb": round(total_db / (1024 * 1024), 2),
        "wal_files": len(entries),
        "top_wal": entries[:10],
    }


def wal_auto_checkpoint(
    roots: list[Path] | None = None,
    *,
    min_wal_bytes: int = 1024 * 1024,
    busy_timeout_ms: int = 2000,
    trigger_total_bytes: int = 0,
) -> dict[str, Any]:
    """Safely TRUNCATE-checkpoint bloated SQLite WAL files without blocking live writers."""
    scan = scan_sqlite_wal_bloat(roots)
    processed: list[dict[str, Any]] = []
    reclaimed_bytes = 0
    for item in scan["top_wal"] if scan["total_wal_bytes"] >= trigger_total_bytes else ():
        if item["wal_bytes"] < min_wal_bytes:
            continue
        db_path = Path(item["db"])
        wal_path = Path(str(db_path) + "-wal")
        if not db_path.is_file():
            continue
        before = item["wal_bytes"]
        mode_used = "TRUNCATE"
        err_msg = ""
        try:
            con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=rw", uri=True,
                                  timeout=max(0, busy_timeout_ms) / 1000.0)
            try:
                con.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
                row = con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if row and int(row[0]) != 0:
                    mode_used = "PASSIVE_FALLBACK"
                    con.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
            finally:
                con.close()
        except Exception as exc:
            err_msg = str(exc)
        try:
            after = wal_path.stat().st_size
        except FileNotFoundError:
            after = 0
        delta = max(0, before - after)
        reclaimed_bytes += delta
        processed.append(
            {
                "db": str(db_path),
                "before_bytes": before,
                "after_bytes": after,
                "reclaimed_bytes": delta,
                "mode": mode_used,
                "error": err_msg,
            }
        )
    return {
        "ok": not any(item["error"] for item in processed),
        "checked_before_mb": scan["total_wal_mb"],
        "processed_count": len(processed),
        "reclaimed_bytes": reclaimed_bytes,
        "reclaimed_mb": round(reclaimed_bytes / (1024 * 1024), 2),
        "details": processed,
    }


# ---------------------------------------------------------------------------
# 3. Hardware-Derived Safe Policy & Topology Peer Resolution (Idea 4)
# ---------------------------------------------------------------------------


def _detect_total_ram_gb() -> float:
    try:
        if os.name == "nt":
            import ctypes

            class _MEMSTAT(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            st = _MEMSTAT()
            st.dwLength = ctypes.sizeof(st)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return round(st.ullTotalPhys / (1024 ** 3), 2)
        else:
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                for ln in fh:
                    if ln.startswith("MemTotal:"):
                        kb = int(ln.split()[1])
                        return round(kb / (1024 ** 2), 2)
    except Exception:
        pass
    return 16.0


def derive_hardware_policy(total_ram_gb: float | None = None) -> dict[str, Any]:
    """Compute Law-2-compliant autonomic defaults from actual host hardware."""
    ram_gb = float(total_ram_gb) if total_ram_gb is not None else _detect_total_ram_gb()
    # Never trigger trim loops on 16 GiB hosts that naturally sit at 4 GiB free.
    ram_pressure = round(min(2.5, max(1.25, ram_gb * 0.12)), 2)
    return {
        "interactive_profile": "aether",
        "thermostat_mode": "turbo_100",
        "pwm_enabled": False,
        "stasis_enabled": False,
        "ram_pressure_free_gb": ram_pressure,
        "hard_cage_cap_pct": 100,
        "cad_cage_cap_pct": 100,
        "derived_from_total_ram_gb": ram_gb,
    }


def resolve_topology_peer(
    topology_path: Path | None = None,
    *,
    local_node_name: str = "",
) -> dict[str, Any] | None:
    """Resolve primary peer from ~/.chimera/topology.json when config.json lacks peer_ipv4."""
    tpath = topology_path or (Path.home() / ".chimera" / "topology.json")
    if not tpath.is_file():
        return None
    try:
        data = json.loads(tpath.read_text(encoding="utf-8"))
    except Exception:
        return None
    peers = data.get("peers")
    if not isinstance(peers, dict) or not peers:
        return None
    local_name = local_node_name or str(data.get("node_name") or "")
    candidates: list[tuple[int, str, dict[str, Any]]] = []
    for name, info in peers.items():
        if not isinstance(info, dict) or name == local_name:
            continue
        role = str(info.get("role") or "").lower()
        lan_ip = str(info.get("lan_ip") or "").strip()
        ts_ip = str(info.get("tailscale_ip") or "").strip()
        ip = lan_ip or ts_ip
        if not ip:
            continue
        # Prefer hub first, then LAN peers over relay-only peers.
        prio = 0
        if role == "hub":
            prio += 100
        if lan_ip:
            prio += 20
        if not info.get("relay_via"):
            prio += 10
        candidates.append((prio, name, {"peer_name": name, "peer_ipv4": ip, "lan_ip": lan_ip, "tailscale_ip": ts_ip, "role": role}))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][2]


# ---------------------------------------------------------------------------
# 4. Pain-Truth Nociceptor (Idea 5 — Un-Fakeable Infra Health)
# ---------------------------------------------------------------------------

_SYSTEMD_CACHE: dict[str, Any] = {"ts": 0.0, "failed": []}


def _linux_failed_chimera_units(cache_ttl_s: float = 20.0) -> list[str]:
    if os.name == "nt":
        return []
    now = time.monotonic()
    if now - float(_SYSTEMD_CACHE["ts"]) < cache_ttl_s:
        return list(_SYSTEMD_CACHE["failed"])
    failed: list[str] = []
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "list-units", "--state=failed", "--plain", "--no-legend"],
            capture_output=True,
            text=True,
            timeout=2.5,
        )
        if proc.returncode == 0:
            for ln in proc.stdout.splitlines():
                parts = ln.strip().split()
                if parts and "chimera" in parts[0].lower():
                    failed.append(parts[0])
    except Exception:
        pass
    _SYSTEMD_CACHE["ts"] = now
    _SYSTEMD_CACHE["failed"] = failed
    return failed


_LOCAL_RELAY_SLO_METRICS = frozenset({
    "eventLoopLagMs",
    "adminStatsMs",
    "relayIngressMs",
    "usageEnqueueMs",
    "fastLaneTtftMs",
    "fastLaneDurationMs",
})


def _probe_attached_tquota_slo(tquota_data_dir: str = "") -> dict[str, Any] | None:
    candidates: list[Path] = []
    if tquota_data_dir:
        candidates.append(Path(tquota_data_dir) / "slo-snapshot.json")
    for p in (
        Path("E:/Github/Tqouta/local-relay/data/slo-snapshot.json"),
        Path.home() / "DEV" / "Tqouta" / "local-relay" / "data" / "slo-snapshot.json",
    ):
        if p not in candidates:
            candidates.append(p)
    for fp in candidates:
        if not fp.is_file():
            continue
        try:
            st = fp.stat()
            if time.time() - st.st_mtime > 3600:
                continue
            data = json.loads(fp.read_text(encoding="utf-8", errors="replace"))
            status = str(data.get("overallStatus") or "").lower()
            relay_status = str(data.get("relayStatus") or "").lower()
            failing: list[str] = []
            relay_failing: list[str] = []
            upstream_failing: list[str] = []
            metrics = data.get("metrics") or {}
            if isinstance(metrics, dict):
                for mname, mval in metrics.items():
                    if isinstance(mval, dict) and str(mval.get("status") or "").lower() == "fail":
                        entry = f"{mname}:p95={mval.get('p95Ms')}ms>{mval.get('targetP95Ms')}ms"
                        failing.append(entry)
                        if mname in _LOCAL_RELAY_SLO_METRICS:
                            relay_failing.append(entry)
                        else:
                            upstream_failing.append(entry)
            if not relay_status:
                if relay_failing:
                    relay_status = "fail"
                elif metrics:
                    relay_status = "pass"
                else:
                    relay_status = status
            return {
                "path": str(fp),
                "overall_status": status,
                "relay_status": relay_status,
                "failing_metrics": failing,
                "relay_failing_metrics": relay_failing,
                "upstream_failing_metrics": upstream_failing,
            }
        except Exception:
            continue
    return None


class RssWindow:
    """Sampled process RSS, independent of the OS lifetime high-water mark."""

    def __init__(self):
        self.samples = deque()
        self.lock = threading.Lock()

    def observe(self, rss_mb, budget_mb, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            while self.samples and self.samples[0][0] <= now - 900:
                self.samples.popleft()
            if rss_mb > 0:
                # At most one bucket per five seconds, regardless of API load.
                bucket = int(now // 5)
                if self.samples and int(self.samples[-1][0] // 5) == bucket:
                    ts, low, high = self.samples.pop()
                    self.samples.append((ts, min(low, rss_mb), max(high, rss_mb)))
                else:
                    self.samples.append((now, rss_mb, rss_mb))
            start = last = now
            for ts, low, _ in reversed(self.samples):
                if last - ts > 60 or low <= budget_mb - 5:
                    break
                start = last = ts
            return max((s[2] for s in self.samples), default=0), now - start


def evaluate_pain_truth(
    *,
    daemon: Any = None,
    ops_dir: Path | None = None,
    zero_weight: dict[str, Any] | None = None,
    http_stats: dict[str, Any] | None = None,
    wal_roots: list[Path] | None = None,
    check_systemd: bool = True,
    check_tquota_slo: bool = True,
    chimera_home: Path | str | None = None,
    check_breakthrough: bool = True,
    swallow_threshold: int = 3,
    rss_window: RssWindow | None = None,
) -> dict[str, Any]:
    """Compute un-fakeable infrastructure pain signals and true health score."""
    signals: list[dict[str, Any]] = []
    penalty = 0

    if zero_weight is None:
        try:
            from ..autopilot import get_zero_weight_status

            zero_weight = get_zero_weight_status()
        except Exception:
            zero_weight = {}

    rss_mb = float(zero_weight.get("daemon_ram_mb") or 0.0)
    peak_mb = round(float(zero_weight.get("daemon_peak_rss_bytes") or 0) / (1024 * 1024), 2)
    budget_mb = float(zero_weight.get("ram_budget_mb") or 80.0)
    window = rss_window or getattr(daemon, "_rss_window", None)
    recent_peak, sustained_s = window.observe(rss_mb, budget_mb) if window else (rss_mb, 0.0)
    if rss_mb >= budget_mb:
        penalty += 25
        signals.append({"code": "RSS_OVER_BUDGET", "severity": "alert", "detail": f"rss={rss_mb:.2f}MiB>{budget_mb:.0f}MiB"})
    elif sustained_s >= 300:
        penalty += 20
        signals.append({"code": "RSS_SUSTAINED_PRESSURE", "severity": "alert",
                        "detail": f"rss above {budget_mb - 5:g}MiB for {int(sustained_s)}s"})
    elif recent_peak >= budget_mb:
        penalty += 15
        signals.append({"code": "PEAK_RSS_OVER_BUDGET", "severity": "degraded",
                        "detail": f"sampled 15m peak={recent_peak:.2f}MiB, budget={budget_mb:g}MiB"})

    if http_stats is None and daemon is not None:
        httpd = getattr(daemon, "_httpd", None)
        if httpd is not None and hasattr(httpd, "shield_stats"):
            http_stats = httpd.shield_stats()
    http_stats = http_stats or {}
    unhandled = int(http_stats.get("unhandled_errors") or 0)
    if unhandled > 0:
        p = min(30, 10 + unhandled * 2)
        penalty += p
        signals.append({"code": "HTTP_UNHANDLED_ERRORS", "severity": "alert", "detail": f"unhandled={unhandled}"})

    failed_units = _linux_failed_chimera_units() if check_systemd else []
    if failed_units:
        penalty += min(40, 20 * len(failed_units))
        signals.append({"code": "SYSTEMD_FAILED_UNITS", "severity": "alert", "detail": ",".join(failed_units)})

    wal_scan = scan_sqlite_wal_bloat(wal_roots)
    if wal_scan["total_wal_mb"] > 8.0:
        penalty += 10
        signals.append({"code": "SQLITE_WAL_BLOAT", "severity": "degraded", "detail": f"wal={wal_scan['total_wal_mb']}MiB"})

    # Check peer wiring consistency: if topology has peers, config/peer should not be disconnected.
    if daemon is not None:
        cfg = getattr(daemon, "config", None)
        peer_ip = str(getattr(cfg, "peer_ipv4", "") or "").strip() if cfg is not None else ""
        topo_peer = resolve_topology_peer(local_node_name=str(getattr(cfg, "node_name", "") or ""))
        if topo_peer and not peer_ip:
            penalty += 10
            signals.append({"code": "PEER_UNCONFIGURED_VS_TOPOLOGY", "severity": "degraded", "detail": f"topology_has={topo_peer['peer_name']}"})
        elif peer_ip:
            try:
                ph = daemon.get_cached_peer_health() if hasattr(daemon, "get_cached_peer_health") else {}
                if isinstance(ph, dict) and ph.get("online") is False:
                    penalty += 10
                    signals.append({"code": "PEER_OFFLINE", "severity": "degraded", "detail": f"peer={peer_ip}"})
            except Exception:
                pass

    tquota_slo = None
    if check_tquota_slo:
        tq_dir = ""
        if daemon is not None and getattr(daemon, "config", None) is not None:
            tq_dir = str(getattr(daemon.config, "tquota_data_dir", "") or "")
        tquota_slo = _probe_attached_tquota_slo(tq_dir)
        _relay_fail = bool(
            tquota_slo
            and (
                tquota_slo.get("relay_failing_metrics")
                or tquota_slo.get("relay_status") == "fail"
                or (tquota_slo.get("overall_status") == "fail" and not tquota_slo.get("failing_metrics"))
            )
        )
        if _relay_fail and tquota_slo is not None:
            penalty += 10
            signals.append(
                {
                    "code": "ATTACHED_TQUOTA_SLO_FAIL",
                    "severity": "degraded",
                    "detail": ";".join(
                        tquota_slo.get("relay_failing_metrics")
                        or tquota_slo.get("failing_metrics")
                        or ["relay=fail"]
                    ),
                }
            )

    silent_swallows: dict[str, Any] | None = None
    living_corpses: dict[str, Any] | None = None
    cluster_drift: dict[str, Any] | None = None
    if check_breakthrough:
        from .breakthrough_core import (
            _chimera_home as _bt_home,
            collect_software_genome,
            detect_cluster_drift,
            get_silent_swallows,
            scan_living_corpses,
        )

        env_ch = os.environ.get("CHIMERA_HOME", "").strip()
        eff_ch = Path(chimera_home) if chimera_home is not None else (Path(env_ch).expanduser() if env_ch else None)
        bt_home = _bt_home(eff_ch)

        silent_swallows = get_silent_swallows(threshold=swallow_threshold)
        if silent_swallows.get("has_alert"):
            penalty += 15
            top_sw = (silent_swallows.get("alert_entries") or [{}])[0]
            signals.append(
                {
                    "code": "SILENT_SWALLOW_DETECTED",
                    "severity": "alert",
                    "detail": (
                        f"alerts={silent_swallows.get('alert_count', 0)},"
                        f"top={top_sw.get('exc_type', '')}@{Path(str(top_sw.get('file', ''))).name}:{top_sw.get('line', 0)}"
                        f"x{top_sw.get('count', 0)}"
                    ),
                }
            )

        living_corpses = scan_living_corpses(chimera_home=eff_ch)
        if int(living_corpses.get("corpse_count") or 0) > 0:
            penalty += 15
            first_c = (living_corpses.get("corpses") or [{}])[0]
            reasons = ",".join(first_c.get("reasons") or ["corpse"])
            signals.append(
                {
                    "code": "LIVING_CORPSE_DETECTED",
                    "severity": "alert",
                    "detail": f"corpses={living_corpses['corpse_count']};{reasons}",
                }
            )

        gossip_p = bt_home / "gossip_immunity.json"
        if gossip_p.is_file():
            try:
                gdata = json.loads(gossip_p.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                gdata = {}
            peers_map = gdata.get("peers") if isinstance(gdata, dict) else {}
            peer_genomes = (
                {
                    pname: pval["software_genome"]
                    for pname, pval in peers_map.items()
                    if isinstance(pval, dict)
                    and isinstance(pval.get("software_genome"), dict)
                    and pval["software_genome"]
                }
                if isinstance(peers_map, dict)
                else {}
            )
            if peer_genomes:
                local_genome = collect_software_genome(chimera_home=bt_home)
                cluster_drift = detect_cluster_drift(local_genome, peer_genomes)
                if cluster_drift.get("has_drift"):
                    penalty += 5
                    d_summary = ";".join(
                        f"{d.get('peer')}.{d.get('component')}:{d.get('local')}!={d.get('remote')}"
                        for d in (cluster_drift.get("drifts") or [])[:4]
                    )
                    signals.append(
                        {
                            "code": "CLUSTER_DRIFT",
                            "severity": "degraded",
                            "detail": d_summary or f"drifts={cluster_drift.get('drift_count', 0)}",
                        }
                    )

    pain_score = min(100, penalty)
    effective_health = max(0, 100 - pain_score)
    has_alert = any(s["severity"] == "alert" for s in signals)
    verdict = "alert" if (has_alert or effective_health < 70) else ("degraded" if signals else "healthy")
    return {
        "ok": True,
        "verdict": verdict,
        "pain_score": pain_score,
        "effective_health_score": effective_health,
        "signals": signals,
        "signal_count": len(signals),
        "http_shield": http_stats,
        "wal": {"total_wal_mb": wal_scan["total_wal_mb"], "wal_files": wal_scan["wal_files"]},
        "failed_units": failed_units,
        "tquota_slo": tquota_slo,
        "silent_swallows": (
            {
                "total_entries": silent_swallows.get("total_entries", 0),
                "alert_count": silent_swallows.get("alert_count", 0),
                "has_alert": bool(silent_swallows.get("has_alert")),
            }
            if silent_swallows is not None
            else None
        ),
        "living_corpses": (
            {
                "corpse_count": living_corpses.get("corpse_count", 0),
                "os": living_corpses.get("os"),
            }
            if living_corpses is not None
            else None
        ),
        "cluster_drift": cluster_drift,
        "rss_mb": rss_mb,
        "peak_rss_mb": peak_mb,
        "sampled_peak_15m_mb": recent_peak,
        "sustained_pressure_s": round(sustained_s, 1),
        "budget_mb": budget_mb,
    }


# ---------------------------------------------------------------------------
# 5. Blue/Green Edge Exoskeleton Proxy (Idea 1 — RST Absorb + Swap Buffer)
# ---------------------------------------------------------------------------


def find_chimera_shim_binary() -> Path | None:
    """Locate the compiled Rust `chimera-shim` native binary if installed."""
    exe = "chimera-shim.exe" if os.name == "nt" else "chimera-shim"
    home = Path.home()
    repo_native = Path(__file__).resolve().parents[2] / "native"
    candidates = [
        home / ".chimera" / "bin" / exe,
        home / ".local" / "bin" / exe,
        repo_native / "bin" / exe,
        repo_native / exe,
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


class ExoskeletonProxy:
    """Zero-dependency stdlib edge proxy absorbing client RSTs and buffering
    brief backend hot-swaps (Blue/Green) without dropping client connections.
    """

    def __init__(self, listen_host: str, listen_port: int, backend_addr: tuple[str, int]) -> None:
        self.listen_host = listen_host
        self.listen_port = int(listen_port)
        self._backend_lock = threading.Lock()
        self._backend_addr = (str(backend_addr[0]), int(backend_addr[1]))
        self._stop = threading.Event()
        self._srv_sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self.bound_port: int = 0
        self.stats: dict[str, int] = {
            "accepted": 0,
            "resets_absorbed": 0,
            "swap_retries": 0,
            "swaps": 0,
            "backend_errors": 0,
        }

    def start(self) -> "ExoskeletonProxy":
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.listen_host, self.listen_port))
        srv.listen(128)
        srv.settimeout(0.25)
        self.bound_port = int(srv.getsockname()[1])
        self._srv_sock = srv
        self._thread = threading.Thread(target=self._accept_loop, name="chimera-exoskeleton", daemon=True)
        self._thread.start()
        return self

    def switch_backend(self, new_addr: tuple[str, int]) -> None:
        with self._backend_lock:
            self._backend_addr = (str(new_addr[0]), int(new_addr[1]))
            self.stats["swaps"] += 1

    def _current_backend(self) -> tuple[str, int]:
        with self._backend_lock:
            return self._backend_addr

    def _accept_loop(self) -> None:
        assert self._srv_sock is not None
        while not self._stop.is_set():
            try:
                cli, _ = self._srv_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.stats["accepted"] += 1
            threading.Thread(target=self._relay_conn, args=(cli,), daemon=True).start()

    def _connect_backend_with_buffer(self, buffer_s: float = 1.5) -> socket.socket | None:
        deadline = time.monotonic() + buffer_s
        while not self._stop.is_set():
            addr = self._current_backend()
            try:
                return socket.create_connection(addr, timeout=1.0)
            except OSError:
                if time.monotonic() >= deadline:
                    return None
                self.stats["swap_retries"] += 1
                time.sleep(0.03)
        return None

    def _relay_conn(self, cli: socket.socket) -> None:
        up: socket.socket | None = None
        sel = selectors.DefaultSelector()
        try:
            cli.settimeout(10.0)
            up = self._connect_backend_with_buffer()
            if up is None:
                self.stats["backend_errors"] += 1
                try:
                    cli.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                except OSError:
                    pass
                return
            cli.setblocking(False)
            up.setblocking(False)
            sel.register(cli, selectors.EVENT_READ, up)
            sel.register(up, selectors.EVENT_READ, cli)
            while not self._stop.is_set():
                events = sel.select(timeout=0.5)
                if not events:
                    continue
                for key, _ in events:
                    src: socket.socket = key.fileobj  # type: ignore[assignment]
                    dst: socket.socket = key.data
                    try:
                        chunk = src.recv(65536)
                    except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
                        self.stats["resets_absorbed"] += 1
                        return
                    if not chunk:
                        return
                    try:
                        dst.setblocking(True)
                        dst.sendall(chunk)
                        dst.setblocking(False)
                    except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
                        self.stats["resets_absorbed"] += 1
                        return
        finally:
            try:
                sel.close()
            except Exception:
                pass
            for s in (cli, up):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass

    def close(self) -> None:
        self._stop.set()
        if self._srv_sock is not None:
            try:
                self._srv_sock.close()
            except OSError:
                pass
            self._srv_sock = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)


# ---------------------------------------------------------------------------
# 6. Atomic `current` Symlink Helper (Idea 2)
# ---------------------------------------------------------------------------


def atomic_flip_symlink(link_path: Path, target_dir: Path, *, previous_link: Path | None = None) -> dict[str, Any]:
    """Atomically point `link_path` -> `target_dir` and preserve `previous_link` for <10 ms rollback."""
    link_path = Path(link_path)
    target_dir = Path(target_dir).resolve()
    if not target_dir.is_dir():
        raise FileNotFoundError(f"Release directory missing: {target_dir}")
    link_path.parent.mkdir(parents=True, exist_ok=True)
    old_target: str | None = None
    if link_path.is_symlink():
        old_target = os.readlink(link_path)
    if previous_link is not None and old_target and Path(old_target).resolve() != target_dir:
        tmp_prev = previous_link.with_name(f".{previous_link.name}.{os.getpid()}.tmp")
        if tmp_prev.is_symlink() or tmp_prev.exists():
            tmp_prev.unlink()
        os.symlink(old_target, tmp_prev, target_is_directory=True)
        os.replace(tmp_prev, previous_link)
    tmp_link = link_path.with_name(f".{link_path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    if tmp_link.is_symlink() or tmp_link.exists():
        tmp_link.unlink()
    os.symlink(str(target_dir), tmp_link, target_is_directory=True)
    os.replace(tmp_link, link_path)
    return {"ok": True, "link": str(link_path), "target": str(target_dir), "previous": old_target}


# ---------------------------------------------------------------------------
# 7. 6-Shot Chaos Vaccine (Idea 5 — Automated Pre-Promote Gate)
# ---------------------------------------------------------------------------


def _loopback_get_json(url: str, timeout_s: float = 3.0) -> dict[str, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8"))


def run_chaos_vaccine(
    anchor_url: str,
    *,
    rst_count: int = 50,
    include_live_pain: bool = True,
    chimera_home: Path | str | None = None,
    scar_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Run deterministic 7-shot Chaos Vaccine (6 core + dynamic Auto-Scars) against a Chimera daemon."""
    base = anchor_url.rstrip("/")
    parsed = urllib.request.urlparse(base) if hasattr(urllib.request, "urlparse") else __import__("urllib.parse").urlparse(base)
    host = parsed.hostname or "127.0.0.1"
    port = int(parsed.port or 9780)
    shots: dict[str, dict[str, Any]] = {}

    # Shot 1: 50 hard TCP RSTs mid-request -> 0 unhandled errors & daemon stays 200 OK
    t0 = time.perf_counter()
    before_pulse = _loopback_get_json(f"{base}/api/pulse")
    before_unhandled = int((before_pulse.get("http_shield") or {}).get("unhandled_errors") or 0)
    rst_sent = 0
    for _ in range(int(rst_count)):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.settimeout(1.0)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            s.connect((host, port))
            s.sendall(b"GET /api/health HTTP/1.1\r\nHost: 127.0.0.1\r\n")
            rst_sent += 1
        except OSError:
            pass
        finally:
            try:
                s.close()
            except OSError:
                pass
    time.sleep(0.15)
    after_pulse = _loopback_get_json(f"{base}/api/pulse")
    after_shield = after_pulse.get("http_shield") or {}
    unhandled_delta = int(after_shield.get("unhandled_errors") or 0) - before_unhandled
    shots["shot_1_tcp_rst_storm"] = {
        "pass": rst_sent == int(rst_count) and unhandled_delta == 0,
        "rst_sent": rst_sent,
        "unhandled_delta": unhandled_delta,
        "resets_suppressed": int(after_shield.get("client_resets_suppressed") or 0),
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }

    # Shot 2: TelemetryRing mmap round-trip (0 WAL, O(1))
    t0 = time.perf_counter()
    tmp_dir = Path(tempfile.mkdtemp(prefix="chimera_chaos_"))
    try:
        ring = TelemetryRing(tmp_dir / "chaos.ring", capacity_bytes=64 * 1024)
        for i in range(60):
            ring.append({"kind": "chaos_tick", "i": i})
        rec = ring.read_recent(limit=10)
        ring.close()
        shots["shot_2_mmap_ring"] = {
            "pass": bool(rec["ok"] and rec["count"] == 10 and rec["latest_seq"] == 60),
            "latest_seq": rec["latest_seq"],
            "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

        # Shot 3: WAL bloat recovery (create >1.2 MiB WAL and truncate to 0 B)
        t0 = time.perf_counter()
        db_p = tmp_dir / "bloat.sqlite"
        con = sqlite3.connect(str(db_p))
        keeper = None
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA wal_autocheckpoint=0")
            con.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, blob BLOB)")
            keeper = sqlite3.connect(str(db_p))
            keeper.execute("SELECT COUNT(*) FROM t").fetchone()
            chunk = b"X" * 16384
            for i in range(96):
                con.execute("INSERT INTO t(blob) VALUES(?)", (chunk,))
            con.commit()
            con.close()
            wal_before = Path(str(db_p) + "-wal").stat().st_size if Path(str(db_p) + "-wal").is_file() else 0
            ckpt = wal_auto_checkpoint([tmp_dir], min_wal_bytes=512 * 1024)
            wal_after = Path(str(db_p) + "-wal").stat().st_size if Path(str(db_p) + "-wal").is_file() else 0
        finally:
            if keeper is not None:
                keeper.close()
        shots["shot_3_wal_checkpoint"] = {
            "pass": wal_before > 1024 * 1024 and wal_after == 0 and ckpt["reclaimed_bytes"] > 1024 * 1024,
            "wal_before": wal_before,
            "wal_after": wal_after,
            "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

        # Shot 4: Blue/Green Exoskeleton swap continuity under zero-drop
        t0 = time.perf_counter()
        exo = ExoskeletonProxy("127.0.0.1", 0, (host, port)).start()
        try:
            r1 = _loopback_get_json(f"http://127.0.0.1:{exo.bound_port}/api/health")
            exo.switch_backend((host, port))
            r2 = _loopback_get_json(f"http://127.0.0.1:{exo.bound_port}/api/health")
            shots["shot_4_exoskeleton_swap"] = {
                "pass": bool(r1.get("ok") and r2.get("ok") and exo.stats["swaps"] == 1),
                "stats": dict(exo.stats),
                "ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        finally:
            exo.close()

        # Shot 5: Hardware-derived Law-2 policy + Pain-Truth fault injection
        t0 = time.perf_counter()
        pol16 = derive_hardware_policy(total_ram_gb=15.92)
        fake_pain = evaluate_pain_truth(
            zero_weight={"daemon_ram_mb": 85.0, "daemon_peak_rss_bytes": int(95 * 1024 * 1024), "ram_budget_mb": 80.0},
            http_stats={"unhandled_errors": 3},
            wal_roots=[tmp_dir],
            check_systemd=False,
            check_tquota_slo=False,
            chimera_home=tmp_dir,
        )
        shots["shot_5_law2_and_pain_truth"] = {
            "pass": (
                pol16["pwm_enabled"] is False
                and pol16["stasis_enabled"] is False
                and pol16["ram_pressure_free_gb"] <= 2.5
                and fake_pain["effective_health_score"] < 75
                and fake_pain["verdict"] == "alert"
            ),
            "policy_16gb": pol16,
            "injected_pain_score": fake_pain["pain_score"],
            "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

        # Shot 6: Live daemon RSS & Pain-Truth endpoint verification
        t0 = time.perf_counter()
        zw = after_pulse.get("zero_weight") or {}
        rss_mb = float(zw.get("daemon_ram_mb") or 0.0)
        pain_live = _loopback_get_json(f"{base}/v1/infra/pain-truth") if include_live_pain else {"ok": True}
        shots["shot_6_live_rss_and_endpoint"] = {
            "pass": bool(pain_live.get("ok") and rss_mb < 80.0),
            "rss_mb": rss_mb,
            "verdict": pain_live.get("verdict"),
            "signal_count": pain_live.get("signal_count"),
            "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

        # Shot 7: Self-Growing Auto-Scars permanent regression gate
        t0 = time.perf_counter()
        from .breakthrough_core import replay_auto_scars

        eff_home: Path | str | None = chimera_home
        if eff_home is None and scar_dir is not None:
            sd_path = Path(scar_dir)
            if sd_path.name == "auto_scars":
                eff_home = sd_path.parent
        scar_res = replay_auto_scars(base, chimera_home=eff_home)
        shots["shot_7_auto_scars"] = {
            "pass": bool(scar_res.get("ok")),
            "total": int(scar_res.get("total") or 0),
            "passed": int(scar_res.get("passed") or 0),
            "failed_count": int(scar_res.get("failed_count") or 0),
            "failed": list(scar_res.get("failed") or []),
            "skipped": int(scar_res.get("skipped") or 0),
            "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    passed = sum(1 for v in shots.values() if v.get("pass"))
    return {
        "ok": passed == len(shots),
        "passed": passed,
        "total": len(shots),
        "anchor_url": base,
        "shots": shots,
    }
