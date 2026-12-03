"""CHIMERA-MYCELIUM: 3-Node Sovereign Mesh, PHANTOM-TRIANGLE Relay, Solar-Shift, Akashic-Teleport & Cold-Vault.

Pure Python stdlib, lazy-loaded (0 B boot RSS until accessed), Law-2/Law-3/Law-6/Law-7 compliant.

Supports three explicit sovereignty modes persisted in `~/.chimera/topology.json`:
  1. `island`     — 100% sovereign loopback-only fortress (zero outbound/inbound mesh traffic, default for fresh installs).
  2. `spore_only` — Loopback-only fortress that allows strictly ONE-WAY read-only `chimera.spore` DNA pulls
                    (PII-scrubbed & QuarantineGuard-verified) while blocking all outbound data/offload.
  3. `federated`  — Authenticated multi-node mesh (`win-desktop <-> svhome Hub <-> DaoChienThang`) using
                    `~/.chimera/peer.secret` constant-time auth for PHANTOM-TRIANGLE relay, Solar-Shift
                    day/night compute placement, Akashic-Teleport handoffs, shared Tquota discovery,
                    and Cold-Vault archival snapshots.
"""

from __future__ import annotations

import base64
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

VALID_MODES = ("federated", "island", "spore_only")

_RELAY_ALLOWED_PREFIXES = (
    "/.well-known/chimera.json",
    "/api/pulse",
    "/v1/prometheus",
    "/v1/topology",
    "/v1/hyperion",
    "/v1/bios",
    "/v1/spore/inspect",
    "/v1/agent/probe-stats",
)

_SENSITIVE_KEY_WORDS = ("secret", "token", "password", "passwd", "api_key", "apikey", "cookie", "authorization")


def _sha256(data: bytes):
    from hashlib import sha256
    return sha256(data)


_MAC_HEX_RE = re.compile(r"^[0-9a-f]{12}$")
_ARP_PAIR_RE = re.compile(
    r"(\d{1,3}(?:\.\d{1,3}){3})\s+([0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5})"
)


def normalize_mac_address(mac: str | None) -> str:
    """Normalize `AA:BB:CC:DD:EE:FF` / `AA-BB-CC-DD-EE-FF` / `AABBCCDDEEFF` -> `aa:bb:cc:dd:ee:ff`."""
    raw = re.sub(r"[^0-9a-fA-F]", "", str(mac or "")).lower()
    if not _MAC_HEX_RE.match(raw) or raw in ("000000000000", "ffffffffffff"):
        return ""
    return ":".join(raw[i : i + 2] for i in range(0, 12, 2))


def build_wol_magic_packet(mac: str) -> bytes:
    """Construct standard 102-byte IEEE 802.3 Wake-on-LAN Magic Packet (`6xFF + 16xMAC`)."""
    norm = normalize_mac_address(mac)
    if not norm:
        raise ValueError(f"invalid_mac_address:{mac!r}")
    mac_bytes = bytes.fromhex(norm.replace(":", ""))
    return (b"\xff" * 6) + (mac_bytes * 16)


def get_local_user_idle_seconds() -> float | None:
    """Zero-spawn human input idle duration via Win32 `GetLastInputInfo` (< 0.02 ms)."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _LastInputInfo(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        lii = _LastInputInfo()
        lii.cbSize = ctypes.sizeof(_LastInputInfo)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            return None
        tick = int(ctypes.windll.kernel32.GetTickCount()) & 0xFFFFFFFF
        elapsed_ms = (tick - int(lii.dwTime)) & 0xFFFFFFFF
        return round(elapsed_ms / 1000.0, 2)
    except Exception:
        return None


def read_system_arp_table() -> dict[str, str]:
    """Return `{ipv4: normalized_mac}` from `/proc/net/arp` (Linux, 0 spawns) or `arp -a` (Windows)."""
    out: dict[str, str] = {}
    proc_arp = Path("/proc/net/arp")
    if proc_arp.is_file():
        try:
            for line in proc_arp.read_text(encoding="ascii", errors="ignore").splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 4:
                    mac_n = normalize_mac_address(parts[3])
                    if mac_n:
                        out[parts[0]] = mac_n
            return out
        except OSError:
            pass
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        try:
            res = subprocess.run(
                ["arp", "-a"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=3.0,
                creationflags=flags,
            )
            for ip_s, mac_s in _ARP_PAIR_RE.findall(res.stdout or ""):
                mac_n = normalize_mac_address(mac_s)
                if mac_n:
                    out[ip_s] = mac_n
        except Exception:
            pass
    return out


def _default_chimera_dir() -> Path:
    env = os.environ.get("CHIMERA_HOME", "").strip()
    if env:
        return Path(env).expanduser()
    return Path.home() / ".chimera"


def _atomic_write_json(path: Path, payload: dict[str, Any], *, chmod_600: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_p = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        if chmod_600 and os.name != "nt":
            try:
                os.chmod(tmp_p, 0o600)
            except OSError:
                pass
        os.replace(tmp_p, path)
    except Exception:
        try:
            tmp_p.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _scrub_dict(obj: Any, *, depth: int = 0) -> Any:
    """Recursively strip any accidental secret-like keys before cross-node teleportation."""
    if depth > 6:
        return None
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(w in kl for w in _SENSITIVE_KEY_WORDS):
                continue
            out[str(k)] = _scrub_dict(v, depth=depth + 1)
        return out
    if isinstance(obj, list):
        return [_scrub_dict(x, depth=depth + 1) for x in obj[:64]]
    if isinstance(obj, str):
        return obj[:600]
    return obj


def _local_ram_gb() -> tuple[float, float]:
    """Zero-subprocess local (free_gb, total_gb) probe."""
    if os.name == "nt":
        try:
            import ctypes

            class _MEM(ctypes.Structure):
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

            st = _MEM()
            st.dwLength = ctypes.sizeof(_MEM)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return (
                    round(st.ullAvailPhys / (1024**3), 2),
                    round(st.ullTotalPhys / (1024**3), 2),
                )
        except Exception:
            pass
    else:
        try:
            info: dict[str, int] = {}
            for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                if line.startswith(("MemTotal:", "MemAvailable:")):
                    parts = line.split()
                    if len(parts) >= 2:
                        info[parts[0].rstrip(":")] = int(parts[1])
            tot = info.get("MemTotal", 0) / (1024**2)
            avail = info.get("MemAvailable", 0) / (1024**2)
            if tot > 0:
                return round(avail, 2), round(tot, 2)
        except Exception:
            pass
    return 0.0, 0.0


def mode_policy(mode: str) -> dict[str, Any]:
    """Return the exact capability & network-isolation contract for a sovereignty mode."""
    m = str(mode or "island").strip().lower()
    if m not in VALID_MODES:
        m = "island"
    if m == "federated":
        return {
            "mode": "federated",
            "bind_recommendation": "0.0.0.0:9780",
            "firewall_scope": "private_lan_and_tailscale_100.64.0.0/10_only",
            "require_peer_auth": True,
            "allow_inbound_peers": True,
            "allow_outbound_relay": True,
            "allow_solar_offload": True,
            "allow_akashic_sync": True,
            "allow_spore_pull": True,
            "allow_cold_vault_remote": True,
            "share_tquota": True,
        }
    if m == "spore_only":
        return {
            "mode": "spore_only",
            "bind_recommendation": "127.0.0.1:9780",
            "firewall_scope": "loopback_only_no_open_ports",
            "require_peer_auth": False,
            "allow_inbound_peers": False,
            "allow_outbound_relay": False,
            "allow_solar_offload": False,
            "allow_akashic_sync": False,
            "allow_spore_pull": True,
            "allow_cold_vault_remote": False,
            "share_tquota": False,
        }
    return {
        "mode": "island",
        "bind_recommendation": "127.0.0.1:9780",
        "firewall_scope": "loopback_only_airgapped",
        "require_peer_auth": False,
        "allow_inbound_peers": False,
        "allow_outbound_relay": False,
        "allow_solar_offload": False,
        "allow_akashic_sync": False,
        "allow_spore_pull": False,
        "allow_cold_vault_remote": False,
        "share_tquota": False,
    }


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout_s: float = 3.0,
) -> tuple[int, dict[str, Any], float]:
    t0 = time.perf_counter()
    import urllib.error
    import urllib.request

    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout_s) as r:
            raw = r.read().decode("utf-8", errors="replace")
            ms = round((time.perf_counter() - t0) * 1000.0, 2)
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = {"ok": True, "raw": raw[:512]}
            return int(r.status), (parsed if isinstance(parsed, dict) else {"ok": True, "data": parsed}), ms
    except urllib.error.HTTPError as exc:
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        try:
            body_txt = exc.read().decode("utf-8", errors="replace")
            parsed = json.loads(body_txt)
        except Exception:
            parsed = {"ok": False, "error": f"http_{exc.code}"}
        return int(exc.code), (parsed if isinstance(parsed, dict) else {"ok": False, "error": str(exc)}), ms
    except Exception as exc:
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return 0, {"ok": False, "error": str(exc)}, ms


class MyceliumMeshEngine:
    """3-Node Sovereign Mesh & Federation Controller (Organ 3 + Organ 5)."""

    def __init__(
        self,
        *,
        chimera_dir: Path | None = None,
        node_name: str | None = None,
    ) -> None:
        self.chimera_dir = Path(chimera_dir) if chimera_dir is not None else _default_chimera_dir()
        self.chimera_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.chimera_dir / "topology.json"
        self.inbox_path = self.chimera_dir / "teleport_inbox.json"
        self.peer_secret_path = self.chimera_dir / "peer.secret"
        self._lock = threading.RLock()
        self._default_node = str(node_name or socket.gethostname() or "chimera-node").strip()
        self._cfg: dict[str, Any] = self._load_config()
        self._last_probe: dict[str, Any] = {}
        self._stats: dict[str, int] = {
            "mode_switches": 0,
            "probes_run": 0,
            "relays_forwarded": 0,
            "relays_blocked": 0,
            "solar_plans": 0,
            "teleports_sent": 0,
            "teleports_received": 0,
            "spore_pulls": 0,
            "cold_snapshots": 0,
            "auth_rejects": 0,
        }

    # --- Configuration & Sovereignty Mode ---

    def _default_config(self) -> dict[str, Any]:
        return {
            "schema": "chimera.mycelium.topology.v1",
            "node_name": self._default_node,
            "role": "workstation",
            "mode": "island",  # Zero-Trust safe default until operator opts in!
            "lan_ip": "",
            "tailscale_ip": "",
            "preferred_tquota_url": "http://127.0.0.1:12500",
            "cold_vault_dir": "",
            "spore_source_url": "",
            "auto_activated": False,
            "peers": {},
            "updated_at": round(time.time(), 3),
        }

    def _load_config(self) -> dict[str, Any]:
        base = self._default_config()
        if self.config_path.is_file():
            try:
                loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    base.update(loaded)
                    if str(base.get("mode") or "").lower() not in VALID_MODES:
                        base["mode"] = "island"
                    if not isinstance(base.get("peers"), dict):
                        base["peers"] = {}
            except Exception:
                pass
        return base

    def _save_config_locked(self) -> None:
        self._cfg["updated_at"] = round(time.time(), 3)
        _atomic_write_json(self.config_path, self._cfg, chmod_600=True)

    @property
    def mode(self) -> str:
        with self._lock:
            return str(self._cfg.get("mode") or "island").lower()

    @property
    def node_name(self) -> str:
        with self._lock:
            return str(self._cfg.get("node_name") or self._default_node)

    @property
    def cold_vault_dir(self) -> str:
        """Return the local CAS/vault setting without polling hardware or reading peer credentials."""
        with self._lock:
            return str(self._cfg.get("cold_vault_dir") or "").strip()

    def get_peer_secret(self) -> str:
        env = os.environ.get("CHIMERA_PEER_SECRET", "").strip()
        if env:
            return env
        if self.peer_secret_path.is_file():
            try:
                return self.peer_secret_path.read_text(encoding="utf-8").strip()
            except OSError:
                return ""
        return ""

    def peer_secret_fingerprint(self) -> str:
        sec = self.get_peer_secret()
        if not sec:
            return ""
        return _sha256(sec.encode("utf-8")).hexdigest()[:12]

    def verify_peer_auth(self, provided_token: str | None, *, is_loopback: bool = False) -> bool:
        """Constant-time verification of `X-Chimera-Peer-Auth` for remote mesh requests."""
        if is_loopback:
            return True
        if self.mode != "federated":
            return False
        sec = self.get_peer_secret()
        tok = str(provided_token or "").strip()
        if tok.lower().startswith("bearer "):
            tok = tok[7:].strip()
        if not sec or not tok:
            with self._lock:
                self._stats["auth_rejects"] += 1
            return False
        from hmac import compare_digest
        ok = compare_digest(sec.encode("utf-8"), tok.encode("utf-8"))
        if not ok:
            with self._lock:
                self._stats["auth_rejects"] += 1
        return ok

    def set_mode(
        self,
        mode: str,
        *,
        reason: str = "",
        role: str | None = None,
        node_name: str | None = None,
        lan_ip: str | None = None,
        tailscale_ip: str | None = None,
        preferred_tquota_url: str | None = None,
        cold_vault_dir: str | None = None,
        spore_source_url: str | None = None,
    ) -> dict[str, Any]:
        m = str(mode or "").strip().lower()
        if m not in VALID_MODES:
            return {"ok": False, "error": f"invalid_mode:{mode}", "valid_modes": list(VALID_MODES)}
        with self._lock:
            prev = self._cfg.get("mode", "island")
            self._cfg["mode"] = m
            if role:
                self._cfg["role"] = str(role).strip()
            if node_name:
                self._cfg["node_name"] = str(node_name).strip()
            if lan_ip is not None:
                self._cfg["lan_ip"] = str(lan_ip).strip()
            if tailscale_ip is not None:
                self._cfg["tailscale_ip"] = str(tailscale_ip).strip()
            if preferred_tquota_url is not None:
                self._cfg["preferred_tquota_url"] = str(preferred_tquota_url).strip()
            if cold_vault_dir is not None:
                self._cfg["cold_vault_dir"] = str(cold_vault_dir).strip()
            if spore_source_url is not None:
                self._cfg["spore_source_url"] = str(spore_source_url).strip()
            if reason:
                self._cfg["last_mode_reason"] = str(reason)[:200]
            self._save_config_locked()
            self._stats["mode_switches"] += 1
            return {
                "ok": True,
                "previous_mode": prev,
                "mode": m,
                "policy": mode_policy(m),
                "config_path": str(self.config_path),
            }

    def register_peer(
        self,
        *,
        name: str,
        endpoints: list[str],
        role: str = "peer",
        lan_ip: str = "",
        tailscale_ip: str = "",
        mac: str = "",
        relay_via: str = "",
        cpu_threads: int = 4,
        ram_gb: float = 8.0,
        cold_vault_dir: str = "",
        tquota_url: str = "",
        capabilities: list[str] | None = None,
    ) -> dict[str, Any]:
        clean_name = str(name or "").strip()
        if not clean_name:
            return {"ok": False, "error": "peer_name_required"}
        clean_eps = [str(e).strip().rstrip("/") for e in (endpoints or []) if str(e).strip()]
        if not clean_eps and not relay_via:
            return {"ok": False, "error": "endpoints_or_relay_via_required"}
        norm_mac = normalize_mac_address(mac)
        with self._lock:
            prev = dict((self._cfg.get("peers") or {}).get(clean_name) or {})
        if not norm_mac:
            norm_mac = normalize_mac_address(prev.get("mac"))
        entry = {
            "name": clean_name,
            "role": str(role or "peer").strip(),
            "endpoints": clean_eps,
            "lan_ip": str(lan_ip or "").strip(),
            "tailscale_ip": str(tailscale_ip or "").strip(),
            "mac": norm_mac,
            "relay_via": str(relay_via or "").strip(),
            "cpu_threads": max(1, int(cpu_threads or 4)),
            "ram_gb": round(float(ram_gb or 8.0), 2),
            "cold_vault_dir": str(cold_vault_dir or "").strip(),
            "tquota_url": str(tquota_url or "").strip(),
            "capabilities": list(capabilities or []),
            "updated_at": round(time.time(), 3),
        }
        with self._lock:
            self._cfg.setdefault("peers", {})[clean_name] = entry
            self._save_config_locked()
        return {"ok": True, "peer": entry, "peers_count": len(self._cfg["peers"])}

    def remove_peer(self, name: str) -> dict[str, Any]:
        clean = str(name or "").strip()
        with self._lock:
            removed = self._cfg.setdefault("peers", {}).pop(clean, None) is not None
            if removed:
                self._save_config_locked()
            return {"ok": True, "removed": removed, "name": clean}

    def list_peers(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(v) for v in (self._cfg.get("peers") or {}).values()]

    # --- PHANTOM-TRIANGLE Smart Probe & Authenticated Hub Relay ---

    def _auth_headers(self) -> dict[str, str]:
        sec = self.get_peer_secret()
        return {"X-Chimera-Peer-Auth": sec} if sec else {}

    def _probe_single_peer(self, peer: dict[str, Any], *, timeout_s: float = 2.5) -> dict[str, Any]:
        name = peer["name"]
        best: dict[str, Any] = {
            "name": name,
            "role": peer.get("role", "peer"),
            "reachable": False,
            "route": "unreachable",
            "endpoint": "",
            "rtt_ms": None,
            "ram_free_gb": None,
            "daemon_ram_mb": None,
            "cpu_threads": peer.get("cpu_threads", 4),
            "ram_gb": peer.get("ram_gb", 8.0),
            "cold_vault_dir": peer.get("cold_vault_dir", ""),
            "error": "",
        }
        # 1) Try direct configured endpoints in priority order (PHANTOM loopback / LAN / Tailscale)
        for ep in peer.get("endpoints") or []:
            code, data, ms = _http_json(f"{ep}/.well-known/chimera.json", timeout_s=timeout_s)
            if code == 200 and data.get("ok"):
                zw = data.get("zero_weight") or {}
                best.update({
                    "reachable": True,
                    "route": "direct",
                    "endpoint": ep,
                    "rtt_ms": ms,
                    "ram_free_gb": zw.get("host_free_ram_gb"),
                    "ram_gb": zw.get("host_total_ram_gb") or peer.get("ram_gb"),
                    "cpu_threads": zw.get("cpu_threads") or peer.get("cpu_threads"),
                    "daemon_ram_mb": zw.get("daemon_ram_mb"),
                    "node_name": data.get("node_name", name),
                    "error": "",
                })
                return best
            best["error"] = str(data.get("error") or f"http_{code}")

        # 2) PHANTOM-TRIANGLE Relay Hop via designated hub (e.g. win-desktop -> svhome -> DaoChienThang!)
        hub_name = str(peer.get("relay_via") or "").strip()
        if hub_name:
            with self._lock:
                hub = (self._cfg.get("peers") or {}).get(hub_name)
            if hub:
                for hep in hub.get("endpoints") or []:
                    code, rdata, ms = _http_json(
                        f"{hep}/v1/topology/relay",
                        method="POST",
                        payload={
                            "target_peer": name,
                            "method": "GET",
                            "path": "/.well-known/chimera.json",
                            "timeout_s": timeout_s,
                        },
                        headers={**self._auth_headers(), "X-Chimera-Relay-Hop": "1"},
                        timeout_s=timeout_s + 1.0,
                    )
                    if code == 200 and rdata.get("ok") and isinstance(rdata.get("body"), dict):
                        inner = rdata["body"]
                        zw = inner.get("zero_weight") or {}
                        best.update({
                            "reachable": True,
                            "route": f"phantom_triangle_via:{hub_name}",
                            "endpoint": f"{hep} -> {rdata.get('resolved_endpoint', name)}",
                            "rtt_ms": ms,
                            "hop_rtt_ms": rdata.get("hop_rtt_ms"),
                            "ram_free_gb": zw.get("host_free_ram_gb"),
                            "ram_gb": zw.get("host_total_ram_gb") or peer.get("ram_gb"),
                            "cpu_threads": zw.get("cpu_threads") or peer.get("cpu_threads"),
                            "daemon_ram_mb": zw.get("daemon_ram_mb"),
                            "node_name": inner.get("node_name", name),
                            "error": "",
                        })
                        return best
                    best["error"] = str(rdata.get("error") or f"relay_http_{code}")
        return best

    def probe_mesh(self, *, timeout_s: float = 2.5) -> dict[str, Any]:
        pol = mode_policy(self.mode)
        if not pol["allow_outbound_relay"]:
            return {
                "ok": True,
                "mode": self.mode,
                "node_name": self.node_name,
                "probed": 0,
                "peers": [],
                "isolation_enforced": True,
                "reason": f"outbound_mesh_disabled_in_{self.mode}_mode",
            }
        peers = self.list_peers()
        results: list[dict[str, Any]] = []
        if peers:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=min(6, len(peers))) as ex:
                futs = [ex.submit(self._probe_single_peer, p, timeout_s=timeout_s) for p in peers]
                for f in futs:
                    try:
                        results.append(f.result(timeout=timeout_s + 2.5))
                    except Exception as exc:
                        results.append({"ok": False, "reachable": False, "error": str(exc)})
        results.sort(key=lambda r: (not r.get("reachable"), r.get("rtt_ms") or 99999.0))
        snap = {
            "ok": True,
            "mode": self.mode,
            "node_name": self.node_name,
            "probed": len(results),
            "reachable_count": sum(1 for r in results if r.get("reachable")),
            "peers": results,
            "ts": round(time.time(), 3),
        }
        with self._lock:
            self._last_probe = snap
            self._stats["probes_run"] += 1
        if snap["reachable_count"] > 0:
            try:
                self.harvest_arp_macs()
            except Exception:
                pass
        return snap

    def harvest_arp_macs(self, arp_override: dict[str, str] | None = None) -> dict[str, Any]:
        """Auto-learn and persist LAN MAC addresses for configured peers from OS ARP cache."""
        arp = arp_override if arp_override is not None else read_system_arp_table()
        updated: dict[str, str] = {}
        if arp:
            with self._lock:
                peers = self._cfg.setdefault("peers", {})
                dirty = False
                for pname, pentry in peers.items():
                    lip = str(pentry.get("lan_ip") or "").strip()
                    if not lip:
                        for ep in pentry.get("endpoints") or []:
                            m_ip = re.search(r"//(\d{1,3}(?:\.\d{1,3}){3})(?::|/|$)", str(ep))
                            if m_ip and not m_ip.group(1).startswith(("127.", "100.")):
                                lip = m_ip.group(1)
                                break
                    if lip and lip in arp:
                        mac_n = normalize_mac_address(arp[lip])
                        if mac_n and pentry.get("mac") != mac_n:
                            pentry["mac"] = mac_n
                            updated[pname] = mac_n
                            dirty = True
                if dirty:
                    self._save_config_locked()
        return {"ok": True, "arp_entries": len(arp), "updated_peers": updated}

    def wake_peer(
        self,
        *,
        name: str = "",
        mac: str = "",
        lan_ip: str = "",
        broadcast_ip: str = "",
        port: int = 9,
        relay_via_hub: bool = True,
    ) -> dict[str, Any]:
        """Wake a sleeping LAN peer via IEEE 802.3 Magic Packet + optional svhome L2 Hub Relay."""
        target_name = str(name or "").strip()
        peer_cfg: dict[str, Any] = {}
        if target_name:
            with self._lock:
                peers = self._cfg.get("peers") or {}
                if target_name in peers:
                    peer_cfg = dict(peers[target_name])
                else:
                    tlow = target_name.lower()
                    for k, v in peers.items():
                        if k.lower() == tlow:
                            peer_cfg = dict(v)
                            target_name = k
                            break

        resolved_mac = normalize_mac_address(mac) or normalize_mac_address(peer_cfg.get("mac"))
        resolved_lan_ip = str(lan_ip or peer_cfg.get("lan_ip") or "").strip()
        if not resolved_mac:
            self.harvest_arp_macs()
            if target_name:
                with self._lock:
                    peer_cfg = dict((self._cfg.get("peers") or {}).get(target_name) or peer_cfg)
                resolved_mac = normalize_mac_address(peer_cfg.get("mac"))
            if not resolved_mac and resolved_lan_ip:
                resolved_mac = normalize_mac_address(read_system_arp_table().get(resolved_lan_ip))

        hub_name = str(peer_cfg.get("relay_via") or "").strip()
        hub_result: dict[str, Any] | None = None

        if not resolved_mac and relay_via_hub and hub_name and mode_policy(self.mode)["allow_outbound_relay"]:
            with self._lock:
                hub = dict((self._cfg.get("peers") or {}).get(hub_name) or {})
            for hep in hub.get("endpoints") or []:
                code, rdata, _ = _http_json(
                    f"{hep}/v1/topology/wake",
                    method="POST",
                    payload={
                        "name": target_name,
                        "lan_ip": resolved_lan_ip,
                        "port": int(port or 9),
                        "relay_via_hub": False,
                    },
                    headers=self._auth_headers(),
                    timeout_s=3.5,
                )
                if code == 200 and rdata.get("ok"):
                    learned = normalize_mac_address(rdata.get("mac"))
                    if learned and target_name:
                        with self._lock:
                            if target_name in (self._cfg.get("peers") or {}):
                                self._cfg["peers"][target_name]["mac"] = learned
                                self._save_config_locked()
                    return {
                        "ok": True,
                        "name": target_name,
                        "mac": learned or rdata.get("mac", ""),
                        "sent_via": f"hub:{hub_name}",
                        "hub_result": rdata,
                    }
                hub_result = rdata

        if not resolved_mac:
            return {
                "ok": False,
                "name": target_name,
                "lan_ip": resolved_lan_ip,
                "error": "mac_address_unknown_power_on_once_or_pass_mac",
                "hint": "Turn on peer once so CHIMERA auto-harvests its MAC from ARP, or supply mac='AA:BB:CC:DD:EE:FF'.",
                "hub_result": hub_result,
            }

        pkt = build_wol_magic_packet(resolved_mac)
        bcast_targets: list[str] = []
        if broadcast_ip:
            bcast_targets.append(str(broadcast_ip).strip())
        else:
            if resolved_lan_ip and re.match(r"^\d{1,3}(?:\.\d{1,3}){3}$", resolved_lan_ip):
                sub_bcast = ".".join(resolved_lan_ip.split(".")[:3] + ["255"])
                if sub_bcast not in bcast_targets:
                    bcast_targets.append(sub_bcast)
            if "255.255.255.255" not in bcast_targets:
                bcast_targets.append("255.255.255.255")

        wol_port = int(port or 9)
        local_sent: list[str] = []
        local_errors: list[str] = []
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                for b_ip in bcast_targets:
                    try:
                        s.sendto(pkt, (b_ip, wol_port))
                        local_sent.append(f"{b_ip}:{wol_port}")
                    except OSError as exc:
                        local_errors.append(f"{b_ip}:{exc}")
        except OSError as exc:
            local_errors.append(str(exc))

        if relay_via_hub and hub_name and mode_policy(self.mode)["allow_outbound_relay"]:
            with self._lock:
                hub = dict((self._cfg.get("peers") or {}).get(hub_name) or {})
            for hep in hub.get("endpoints") or []:
                code, rdata, _ = _http_json(
                    f"{hep}/v1/topology/wake",
                    method="POST",
                    payload={
                        "name": target_name,
                        "mac": resolved_mac,
                        "lan_ip": resolved_lan_ip,
                        "port": wol_port,
                        "relay_via_hub": False,
                    },
                    headers=self._auth_headers(),
                    timeout_s=3.5,
                )
                hub_result = rdata
                if code == 200 and rdata.get("ok"):
                    break

        ok_any = bool(local_sent) or bool(hub_result and hub_result.get("ok"))
        return {
            "ok": ok_any,
            "name": target_name,
            "mac": resolved_mac,
            "packet_bytes": len(pkt),
            "local_broadcasts": local_sent,
            "local_errors": local_errors,
            "hub_relay": hub_result,
        }

    def relay_to_peer(
        self,
        *,
        target_peer: str,
        method: str = "GET",
        path: str = "/.well-known/chimera.json",
        payload: dict[str, Any] | None = None,
        timeout_s: float = 3.5,
        hop_count: int = 0,
    ) -> dict[str, Any]:
        """PHANTOM-TRIANGLE authenticated single-hop relay (anti-SSRF + anti-loop)."""
        if self.mode != "federated":
            with self._lock:
                self._stats["relays_blocked"] += 1
            return {"ok": False, "status": 403, "error": f"sovereign_{self.mode}_blocked"}
        if hop_count > 1:
            with self._lock:
                self._stats["relays_blocked"] += 1
            return {"ok": False, "status": 400, "error": "max_relay_hops_exceeded"}
        clean_path = str(path or "").strip()
        if not clean_path.startswith("/") or ".." in clean_path or "://" in clean_path:
            return {"ok": False, "status": 400, "error": "invalid_relay_path"}
        if not any(clean_path == p or clean_path.startswith(p) for p in _RELAY_ALLOWED_PREFIXES):
            with self._lock:
                self._stats["relays_blocked"] += 1
            return {"ok": False, "status": 403, "error": f"relay_path_not_allowlisted:{clean_path}"}

        with self._lock:
            peer = (self._cfg.get("peers") or {}).get(str(target_peer or "").strip())
        if not peer:
            return {"ok": False, "status": 404, "error": f"unknown_peer:{target_peer}"}

        m = str(method or "GET").upper()
        if m not in ("GET", "POST"):
            return {"ok": False, "status": 405, "error": f"unsupported_method:{m}"}

        last_err = "no_endpoints"
        for ep in peer.get("endpoints") or []:
            code, body, ms = _http_json(
                f"{ep}{clean_path}",
                method=m,
                payload=payload if m == "POST" else None,
                headers={**self._auth_headers(), "X-Chimera-Relay-Hop": str(hop_count + 1)},
                timeout_s=float(timeout_s or 3.5),
            )
            if code > 0:
                with self._lock:
                    self._stats["relays_forwarded"] += 1
                return {
                    "ok": 200 <= code < 300,
                    "status": code,
                    "target_peer": peer["name"],
                    "resolved_endpoint": ep,
                    "hop_rtt_ms": ms,
                    "body": body,
                }
            last_err = str(body.get("error") or "connect_failed")
        return {"ok": False, "status": 502, "error": f"peer_unreachable:{target_peer}:{last_err}"}

    # --- SOLAR-SHIFT Day/Night Compute & Cold-Vault Placement Scheduler ---

    def plan_solar_shift(
        self,
        *,
        workload: str = "heavy_test",
        min_free_ram_gb: float = 2.0,
        local_user_active: bool = True,
        refresh_probe: bool = False,
    ) -> dict[str, Any]:
        """Select the optimal execution node respecting Law 2 (local smoothness) & Law 3 (svhome fuse)."""
        free_gb, total_gb = _local_ram_gb()
        local_threads = os.cpu_count() or 4
        with self._lock:
            self._stats["solar_plans"] += 1
            local_role = str(self._cfg.get("role") or "workstation")
            local_vault = str(self._cfg.get("cold_vault_dir") or "")

        if self.mode != "federated":
            return {
                "ok": True,
                "mode": self.mode,
                "workload": workload,
                "selected_node": self.node_name,
                "route": "local",
                "reason": f"sovereign_{self.mode}_local_only",
                "candidates": [
                    {
                        "name": self.node_name,
                        "role": local_role,
                        "route": "local",
                        "free_ram_gb": free_gb,
                        "cpu_threads": local_threads,
                        "score": 100.0,
                    }
                ],
            }

        probe = self.probe_mesh() if (refresh_probe or not self._last_probe) else self._last_probe
        candidates: list[dict[str, Any]] = []

        # Score local host (penalized when user is actively working on workstation -> shift heavy batch off-host!)
        local_score = (local_threads * 3.0) + (free_gb * 4.0) - (35.0 if (local_user_active and workload != "interactive") else 0.0)
        if workload == "cold_archive" and local_vault:
            local_score += 40.0
        candidates.append({
            "name": self.node_name,
            "role": local_role,
            "route": "local",
            "rtt_ms": 0.0,
            "free_ram_gb": free_gb,
            "total_ram_gb": total_gb,
            "cpu_threads": local_threads,
            "cold_vault_dir": local_vault,
            "score": round(local_score, 2),
        })

        for p in probe.get("peers") or []:
            if not p.get("reachable"):
                continue
            p_free = float(p.get("ram_free_gb") if p.get("ram_free_gb") is not None else (float(p.get("ram_gb") or 8.0) * 0.45))
            p_threads = int(p.get("cpu_threads") or 4)
            p_rtt = float(p.get("rtt_ms") or 50.0)
            p_role = str(p.get("role") or "peer")
            # Law 3 peer_guard fuse: protect svhome or any constrained node below min_free_ram_gb
            if p_free < min_free_ram_gb:
                continue
            score = (p_threads * 3.5) + (p_free * 4.0) - min(30.0, p_rtt * 0.18)
            if p_role == "home_forge" and workload in ("heavy_test", "build", "mirror_race", "evolution"):
                score += 18.0
            if workload == "cold_archive" and p.get("cold_vault_dir"):
                score += 45.0
            if p_role == "hub" and p_free < 3.0:
                score -= 25.0  # Protect 24/7 brainstem RAM headroom
            candidates.append({
                "name": p["name"],
                "role": p_role,
                "route": p.get("route", "direct"),
                "endpoint": p.get("endpoint", ""),
                "rtt_ms": p_rtt,
                "free_ram_gb": round(p_free, 2),
                "cpu_threads": p_threads,
                "cold_vault_dir": p.get("cold_vault_dir", ""),
                "score": round(score, 2),
            })

        candidates.sort(key=lambda c: -float(c["score"]))
        winner = candidates[0]
        elastic_wake = None
        if (
            self.mode == "federated"
            and winner["name"] == self.node_name
            and free_gb < 8.5
            and workload in ("heavy_test", "build", "csharp_solution_build", "autocad_batch", "swarm_burst")
        ):
            elastic_wake = self.evaluate_elastic_forge(workload=workload, auto_wake=True)
        return {
            "ok": True,
            "mode": self.mode,
            "workload": workload,
            "selected_node": winner["name"],
            "selected_route": winner["route"],
            "reason": (
                f"solar_shift_offload_to_{winner['name']}"
                if winner["name"] != self.node_name
                else "local_best_available"
            ),
            "candidates": candidates,
            "elastic_forge": elastic_wake,
        }

    # --- Mutation 4: Elastic Bare-Metal Serverless (DaoChienThang Auto-Wake / S3 Sleep Guard) ---

    def evaluate_elastic_forge(
        self,
        *,
        workload: str = "heavy_test",
        cpu_pct: float | None = None,
        auto_wake: bool = True,
        wake_cooldown_s: float = 180.0,
    ) -> dict[str, Any]:
        """Auto-wake sleeping Windows Forge peers (`DaoChienThang`) when primary workstation is pressured."""
        if self.mode != "federated":
            return {"ok": True, "action": "noop_non_federated", "mode": self.mode}
        free_gb, _ = _local_ram_gb()
        pressured = (
            free_gb < 8.5
            or (cpu_pct is not None and float(cpu_pct) >= 65.0)
            or workload in ("csharp_solution_build", "autocad_batch", "swarm_burst")
        )
        if not pressured:
            return {"ok": True, "action": "local_headroom_sufficient", "free_ram_gb": free_gb}

        probe = self._last_probe or self.probe_mesh(timeout_s=2.0)
        online_names = {str(p.get("name")) for p in (probe.get("peers") or []) if p.get("reachable")}
        with self._lock:
            peers_map = dict(self._cfg.get("peers") or {})
            wake_hist = self._stats.setdefault("elastic_wakes", {})

        sleeping_forges: list[dict[str, Any]] = []
        for pname, pcfg in peers_map.items():
            if pname in online_names:
                continue
            role = str(pcfg.get("role") or "peer").lower()
            # Prefer Windows/workstation/forge peers (not 24/7 hub) that have MAC or hub relay
            if role in ("hub",):
                continue
            if pcfg.get("mac") or pcfg.get("relay_via") or pcfg.get("lan_ip"):
                sleeping_forges.append(dict(pcfg))

        if not sleeping_forges:
            return {"ok": True, "action": "no_sleeping_forge_peers", "online_peers": sorted(online_names)}

        target = sleeping_forges[0]
        tname = target["name"]
        now_s = time.time()
        last_w = float((wake_hist.get(tname) if isinstance(wake_hist, dict) else 0.0) or 0.0)
        if (now_s - last_w) < wake_cooldown_s:
            return {
                "ok": True,
                "action": "wake_cooldown_active",
                "target_peer": tname,
                "cooldown_remaining_s": round(wake_cooldown_s - (now_s - last_w), 1),
            }

        if not auto_wake:
            return {"ok": True, "action": "would_wake", "target_peer": tname}

        wres = self.wake_peer(name=tname)
        if wres.get("ok"):
            with self._lock:
                self._stats.setdefault("elastic_wakes", {})[tname] = round(now_s, 3)
        return {
            "ok": bool(wres.get("ok")),
            "action": "wol_dispatched" if wres.get("ok") else "wol_failed",
            "target_peer": tname,
            "free_ram_gb": free_gb,
            "wake_result": wres,
        }

    def evaluate_idle_sleep_guard(
        self,
        *,
        idle_threshold_s: float = 900.0,
        active_jobs: int = 0,
        execute_sleep: bool = False,
    ) -> dict[str, Any]:
        """Guard S3 Modern/Suspend Sleep on opt-in elastic forge nodes (never sleeps primary operator host)."""
        with self._lock:
            allow_cfg = bool(self._cfg.get("elastic_auto_sleep", False))
        idle_s = get_local_user_idle_seconds()
        eligible = (
            allow_cfg
            and int(active_jobs) <= 0
            and (idle_s is not None and idle_s >= float(idle_threshold_s))
        )
        slept = False
        if eligible and execute_sleep and os.name == "nt":
            try:
                import ctypes

                # SetSuspendState(bHibernate=0, bForce=0, bWakeupEventsDisabled=0) -> S3 Sleep with WoL armed!
                slept = bool(ctypes.windll.powrprof.SetSuspendState(0, 0, 0))
            except Exception as exc:
                return {
                    "ok": False,
                    "eligible": eligible,
                    "elastic_auto_sleep": allow_cfg,
                    "user_idle_s": idle_s,
                    "error": str(exc),
                }
        return {
            "ok": True,
            "eligible": eligible,
            "slept": slept,
            "elastic_auto_sleep": allow_cfg,
            "user_idle_s": idle_s,
            "idle_threshold_s": float(idle_threshold_s),
            "active_jobs": int(active_jobs),
        }

    # --- AKASHIC-TELEPORT (Day <-> Night Cognitive Continuity <1s) ---

    def export_teleport_capsule(self, *, max_antibodies: int = 12) -> dict[str, Any]:
        """Export PII-scrubbed cognitive continuity capsule (antibodies + axioms + spore digest)."""
        antibodies: list[dict[str, Any]] = []
        ab_path = self.chimera_dir / "antibodies.json"
        if ab_path.is_file():
            try:
                raw_ab = json.loads(ab_path.read_text(encoding="utf-8"))
                if isinstance(raw_ab, list):
                    antibodies = [_scrub_dict(x) for x in raw_ab[:max_antibodies]]
                elif isinstance(raw_ab, dict):
                    vals = raw_ab.get("antibodies") or list(raw_ab.values())
                    if isinstance(vals, list):
                        antibodies = [_scrub_dict(x) for x in vals[:max_antibodies]]
            except Exception:
                pass

        spore_path = self.chimera_dir / "chimera.spore"
        spore_sha = ""
        spore_bytes = 0
        if spore_path.is_file():
            try:
                b = spore_path.read_bytes()
                spore_sha = _sha256(b).hexdigest()
                spore_bytes = len(b)
            except OSError:
                pass

        axioms_summary = ""
        try:
            from .prometheus import get_prometheus_core

            axioms_summary = get_prometheus_core().axioms.birth_primer_summary(max_chars=420)
        except Exception:
            pass

        body = {
            "schema": "chimera.akashic_teleport.v1",
            "source_node": self.node_name,
            "role": self._cfg.get("role", "workstation"),
            "ts": round(time.time(), 3),
            "spore_sha256": spore_sha,
            "spore_bytes": spore_bytes,
            "axioms_summary": axioms_summary,
            "antibodies": antibodies,
        }
        digest = _sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        body["capsule_sha256"] = digest
        return {"ok": True, "capsule": body}

    def apply_teleport_capsule(self, capsule: dict[str, Any]) -> dict[str, Any]:
        """Verify SHA-256 and store incoming cognitive continuity capsule without mutating user rules."""
        if self.mode != "federated":
            return {"ok": False, "status": 403, "error": f"sovereign_{self.mode}_blocked"}
        if not isinstance(capsule, dict):
            return {"ok": False, "status": 400, "error": "invalid_capsule"}
        given_sha = str(capsule.get("capsule_sha256") or "")
        check_obj = {k: v for k, v in capsule.items() if k != "capsule_sha256"}
        calc_sha = _sha256(json.dumps(check_obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        from hmac import compare_digest
        if given_sha and not compare_digest(given_sha, calc_sha):
            return {"ok": False, "status": 400, "error": "capsule_sha256_mismatch"}

        clean_cap = _scrub_dict(check_obj)
        clean_cap["capsule_sha256"] = calc_sha
        clean_cap["received_at"] = round(time.time(), 3)

        with self._lock:
            inbox: dict[str, Any] = {"schema": "chimera.teleport_inbox.v1", "by_source": {}}
            if self.inbox_path.is_file():
                try:
                    loaded = json.loads(self.inbox_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict) and isinstance(loaded.get("by_source"), dict):
                        inbox = loaded
                except Exception:
                    pass
            src_node = str(clean_cap.get("source_node") or "unknown")
            inbox["by_source"][src_node] = clean_cap
            _atomic_write_json(self.inbox_path, inbox, chmod_600=True)
            self._stats["teleports_received"] += 1

        return {
            "ok": True,
            "source_node": src_node,
            "capsule_sha256": calc_sha,
            "antibodies_received": len(clean_cap.get("antibodies") or []),
            "inbox_path": str(self.inbox_path),
        }

    def teleport_sync(self, *, target_peer: str = "", timeout_s: float = 4.0) -> dict[str, Any]:
        """Push local Akashic-Teleport capsule to a federated peer (direct or via PHANTOM-TRIANGLE hub)."""
        if self.mode != "federated":
            return {"ok": False, "status": 403, "error": f"sovereign_{self.mode}_blocked"}
        cap = self.export_teleport_capsule()["capsule"]
        tgt = str(target_peer or "").strip()
        with self._lock:
            peers_map = dict(self._cfg.get("peers") or {})
            if not tgt and peers_map:
                # Auto-pick primary peer for 1-click UI sync: prefer non-hub forge/workstation, else first peer
                non_hub = [k for k, v in peers_map.items() if str(v.get("role") or "") != "hub"]
                tgt = non_hub[0] if non_hub else next(iter(peers_map))
            peer = peers_map.get(tgt)
        if not peer:
            return {"ok": False, "status": 404, "error": f"unknown_peer:{tgt}"}
        target_peer = tgt

        # Try direct endpoints first
        for ep in peer.get("endpoints") or []:
            code, res, ms = _http_json(
                f"{ep}/v1/topology/teleport/receive",
                method="POST",
                payload={"capsule": cap},
                headers=self._auth_headers(),
                timeout_s=timeout_s,
            )
            if 200 <= code < 300 and res.get("ok"):
                with self._lock:
                    self._stats["teleports_sent"] += 1
                return {"ok": True, "route": "direct", "endpoint": ep, "rtt_ms": ms, "remote": res}

        # Fallback to PHANTOM-TRIANGLE hub relay
        hub_name = str(peer.get("relay_via") or "").strip()
        if hub_name:
            with self._lock:
                hub = (self._cfg.get("peers") or {}).get(hub_name)
            if hub:
                for hep in hub.get("endpoints") or []:
                    code, res, ms = _http_json(
                        f"{hep}/v1/topology/relay",
                        method="POST",
                        payload={
                            "target_peer": target_peer,
                            "method": "POST",
                            "path": "/v1/topology/teleport/receive",
                            "payload": {"capsule": cap},
                            "timeout_s": timeout_s,
                        },
                        headers={**self._auth_headers(), "X-Chimera-Relay-Hop": "1"},
                        timeout_s=timeout_s + 1.5,
                    )
                    if 200 <= code < 300 and res.get("ok"):
                        with self._lock:
                            self._stats["teleports_sent"] += 1
                        return {
                            "ok": True,
                            "route": f"phantom_triangle_via:{hub_name}",
                            "endpoint": hep,
                            "rtt_ms": ms,
                            "remote": res.get("body"),
                        }
        return {"ok": False, "status": 502, "error": f"teleport_failed:{target_peer}"}

    # --- One-Way Read-Only Spore Pull (Works in BOTH `spore_only` AND `federated`, Blocked in `island`!) ---

    def export_spore_b64(self) -> dict[str, Any]:
        """Serve read-only `chimera.spore` bytes (already PII/secret-filtered by SporeEngine)."""
        spore_path = self.chimera_dir / "chimera.spore"
        if not spore_path.is_file():
            return {"ok": False, "status": 404, "error": "spore_not_found"}
        raw = spore_path.read_bytes()
        if len(raw) > 2 * 1024 * 1024:
            return {"ok": False, "status": 413, "error": "spore_exceeds_2mb_limit"}
        return {
            "ok": True,
            "source_node": self.node_name,
            "bytes": len(raw),
            "sha256": _sha256(raw).hexdigest(),
            "spore_b64": base64.b64encode(raw).decode("ascii"),
        }

    def pull_spore_oneway(
        self,
        *,
        source_url: str = "",
        hatch: bool = True,
        timeout_s: float = 5.0,
    ) -> dict[str, Any]:
        """Pull sanitized `chimera.spore` ONE-WAY without transmitting any local code/logs/secrets."""
        pol = mode_policy(self.mode)
        if not pol["allow_spore_pull"]:
            return {
                "ok": False,
                "status": 403,
                "error": "sovereign_island_blocks_spore_pull",
                "hint": "Switch to `spore_only` or `federated` mode to enable one-way spore updates.",
            }
        src = str(source_url or self._cfg.get("spore_source_url") or "").strip().rstrip("/")
        if not src:
            with self._lock:
                peers_vals = list((self._cfg.get("peers") or {}).values())
            # Prefer hub peer endpoint, else first peer endpoint for 1-click Spore Pull
            ordered = sorted(peers_vals, key=lambda p: 0 if str(p.get("role") or "") == "hub" else 1)
            for p in ordered:
                eps = p.get("endpoints") or []
                if eps:
                    src = str(eps[0]).strip().rstrip("/")
                    break
        if not src:
            return {"ok": False, "status": 400, "error": "spore_source_url_required"}
        url = src if src.endswith("/v1/topology/spore/download") else f"{src}/v1/topology/spore/download"
        code, data, ms = _http_json(url, headers=self._auth_headers(), timeout_s=timeout_s)
        if code != 200 or not data.get("ok") or not data.get("spore_b64"):
            return {"ok": False, "status": code or 502, "error": str(data.get("error") or f"pull_http_{code}")}
        raw = base64.b64decode(str(data["spore_b64"]).encode("ascii"))
        calc_sha = _sha256(raw).hexdigest()
        from hmac import compare_digest
        if data.get("sha256") and not compare_digest(str(data["sha256"]), calc_sha):
            return {"ok": False, "status": 400, "error": "spore_sha256_mismatch"}

        dst = self.chimera_dir / "chimera.spore"
        tmp = self.chimera_dir / ".chimera.spore.pull.tmp"
        tmp.write_bytes(raw)
        os.replace(tmp, dst)

        hatched: dict[str, Any] | None = None
        if hatch:
            try:
                from .spore import SporeEngine

                eng = SporeEngine(chimera_dir=self.chimera_dir)
                hatched = eng.hatch(str(dst))
            except Exception as exc:
                hatched = {"ok": False, "error": str(exc)}

        with self._lock:
            self._stats["spore_pulls"] += 1
        return {
            "ok": True,
            "mode": self.mode,
            "one_way_zero_upload": True,
            "bytes": len(raw),
            "sha256": calc_sha,
            "rtt_ms": ms,
            "source": src,
            "hatched": hatched,
        }

    # --- COLD-VAULT Archival Snapshots (e.g. DaoChienThang F:\ChimeraColdVault 340 GB) ---

    def snapshot_cold_vault(
        self,
        *,
        vault_dir: str = "",
        label: str = "auto",
        max_keep: int = 14,
    ) -> dict[str, Any]:
        """Write a bounded, secret-free, SHA-256-verified archive snapshot to Cold-Vault storage."""
        target_str = str(vault_dir or self._cfg.get("cold_vault_dir") or "").strip()
        if not target_str:
            target_str = str(self.chimera_dir / "cold_vault")
        vdir = Path(target_str).expanduser()
        vdir.mkdir(parents=True, exist_ok=True)

        safe_label = "".join(ch for ch in str(label or "auto") if ch.isalnum() or ch in ("-", "_"))[:24] or "auto"
        ts_tag = time.strftime("%Y%m%d_%H%M%S")
        zip_path = vdir / f"chimera_vault_{self.node_name}_{safe_label}_{ts_tag}.zip"

        # Strictly whitelist non-secret knowledge files (NEVER pack peer.secret or credentials!)
        whitelist = [
            "chimera.spore",
            "antibodies.json",
            "playbooks.json",
            "model_dna.json",
            "teleport_inbox.json",
            "noosphere_vitals.json",
            "topology.json",
        ]
        packed: list[str] = []
        import zipfile

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel in whitelist:
                fp = self.chimera_dir / rel
                if fp.is_file() and fp.stat().st_size <= 5 * 1024 * 1024:
                    zf.write(fp, arcname=rel)
                    packed.append(rel)
            # Include Prometheus axioms if present
            ax_db = self.chimera_dir / "prometheus" / "axioms.sqlite"
            if ax_db.is_file() and ax_db.stat().st_size <= 5 * 1024 * 1024:
                zf.write(ax_db, arcname="prometheus/axioms.sqlite")
                packed.append("prometheus/axioms.sqlite")

        raw = zip_path.read_bytes()
        sha = _sha256(raw).hexdigest()
        (vdir / "LATEST_MANIFEST.json").write_text(
            json.dumps(
                {
                    "node_name": self.node_name,
                    "latest_file": zip_path.name,
                    "bytes": len(raw),
                    "sha256": sha,
                    "packed_files": packed,
                    "ts": round(time.time(), 3),
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        # Rolling retention
        snaps = sorted(vdir.glob("chimera_vault_*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
        pruned = 0
        for old in snaps[max(1, int(max_keep)) :]:
            try:
                old.unlink()
                pruned += 1
            except OSError:
                pass

        try:
            usage = shutil.disk_usage(vdir)
            free_gb = round(usage.free / (1024**3), 2)
        except OSError:
            free_gb = 0.0

        with self._lock:
            self._stats["cold_snapshots"] += 1
        return {
            "ok": True,
            "vault_dir": str(vdir),
            "snapshot_file": str(zip_path),
            "bytes": len(raw),
            "sha256": sha,
            "packed_files": packed,
            "pruned_old": pruned,
            "vault_free_gb": free_gb,
        }

    # --- Unified Status & Dispatch ---

    def status(self) -> dict[str, Any]:
        free_gb, total_gb = _local_ram_gb()
        with self._lock:
            cfg = dict(self._cfg)
            st = dict(self._stats)
            last_p = dict(self._last_probe) if self._last_probe else None
        m = str(cfg.get("mode") or "island").lower()
        return {
            "ok": True,
            "schema": "chimera.mycelium.v1",
            "node_name": cfg.get("node_name", self._default_node),
            "role": cfg.get("role", "workstation"),
            "os": platform.system().lower(),
            "mode": m,
            "policy": mode_policy(m),
            "lan_ip": cfg.get("lan_ip", ""),
            "tailscale_ip": cfg.get("tailscale_ip", ""),
            "preferred_tquota_url": cfg.get("preferred_tquota_url", "http://127.0.0.1:12500"),
            "cold_vault_dir": cfg.get("cold_vault_dir", ""),
            "spore_source_url": cfg.get("spore_source_url", ""),
            "peer_secret_configured": bool(self.get_peer_secret()),
            "peer_secret_fp": self.peer_secret_fingerprint(),
            "local_ram_free_gb": free_gb,
            "local_ram_total_gb": total_gb,
            "local_cpu_threads": os.cpu_count() or 4,
            "peers_count": len(cfg.get("peers") or {}),
            "peers": list((cfg.get("peers") or {}).values()),
            "last_probe": last_p,
            "stats": st,
        }

    def dispatch(self, action: str, **kwargs: Any) -> dict[str, Any]:
        act = str(action or "status").strip().lower()
        if act == "status":
            return self.status()
        if act == "set_mode":
            return self.set_mode(
                str(kwargs.get("mode") or ""),
                reason=str(kwargs.get("reason") or ""),
                role=kwargs.get("role"),
                node_name=kwargs.get("node_name"),
                lan_ip=kwargs.get("lan_ip"),
                tailscale_ip=kwargs.get("tailscale_ip"),
                preferred_tquota_url=kwargs.get("preferred_tquota_url"),
                cold_vault_dir=kwargs.get("cold_vault_dir"),
                spore_source_url=kwargs.get("spore_source_url"),
            )
        if act == "register_peer":
            return self.register_peer(
                name=str(kwargs.get("name") or ""),
                endpoints=list(kwargs.get("endpoints") or []),
                role=str(kwargs.get("role") or "peer"),
                lan_ip=str(kwargs.get("lan_ip") or ""),
                tailscale_ip=str(kwargs.get("tailscale_ip") or ""),
                mac=str(kwargs.get("mac") or ""),
                relay_via=str(kwargs.get("relay_via") or ""),
                cpu_threads=int(kwargs.get("cpu_threads") or 4),
                ram_gb=float(kwargs.get("ram_gb") or 8.0),
                cold_vault_dir=str(kwargs.get("cold_vault_dir") or ""),
                tquota_url=str(kwargs.get("tquota_url") or ""),
                capabilities=list(kwargs.get("capabilities") or []),
            )
        if act == "remove_peer":
            return self.remove_peer(str(kwargs.get("name") or ""))
        if act == "probe":
            return self.probe_mesh(timeout_s=float(kwargs.get("timeout_s") or 2.5))
        if act == "solar_plan":
            return self.plan_solar_shift(
                workload=str(kwargs.get("workload") or "heavy_test"),
                min_free_ram_gb=float(kwargs.get("min_free_ram_gb") or 2.0),
                local_user_active=bool(kwargs.get("local_user_active", True)),
                refresh_probe=bool(kwargs.get("refresh_probe", False)),
            )
        if act == "teleport_export":
            return self.export_teleport_capsule()
        if act == "teleport_sync":
            return self.teleport_sync(
                target_peer=str(kwargs.get("target_peer") or ""),
                timeout_s=float(kwargs.get("timeout_s") or 4.0),
            )
        if act == "spore_pull":
            return self.pull_spore_oneway(
                source_url=str(kwargs.get("source_url") or ""),
                hatch=bool(kwargs.get("hatch", True)),
                timeout_s=float(kwargs.get("timeout_s") or 5.0),
            )
        if act == "cold_vault":
            return self.snapshot_cold_vault(
                vault_dir=str(kwargs.get("vault_dir") or ""),
                label=str(kwargs.get("label") or "auto"),
            )
        if act == "wake":
            return self.wake_peer(
                name=str(kwargs.get("name") or kwargs.get("peer") or ""),
                mac=str(kwargs.get("mac") or ""),
                lan_ip=str(kwargs.get("lan_ip") or ""),
                broadcast_ip=str(kwargs.get("broadcast_ip") or ""),
                port=int(kwargs.get("port") or 9),
                relay_via_hub=bool(kwargs.get("relay_via_hub", True)),
            )
        if act == "harvest_macs":
            return self.harvest_arp_macs()
        if act == "elastic_forge":
            return self.evaluate_elastic_forge(
                workload=str(kwargs.get("workload") or "heavy_test"),
                cpu_pct=float(kwargs["cpu_pct"]) if kwargs.get("cpu_pct") is not None else None,
                auto_wake=bool(kwargs.get("auto_wake", True)),
                wake_cooldown_s=float(kwargs.get("wake_cooldown_s") or 180.0),
            )
        if act == "elastic_sleep":
            return self.evaluate_idle_sleep_guard(
                idle_threshold_s=float(kwargs.get("idle_threshold_s") or 900.0),
                active_jobs=int(kwargs.get("active_jobs") or 0),
                execute_sleep=bool(kwargs.get("execute_sleep", False)),
            )
        return {"ok": False, "error": f"unknown_topology_action:{act}"}


_DEFAULT_MESH_LOCK = threading.Lock()
_DEFAULT_MESH: MyceliumMeshEngine | None = None


def get_mycelium_mesh() -> MyceliumMeshEngine:
    global _DEFAULT_MESH
    with _DEFAULT_MESH_LOCK:
        if _DEFAULT_MESH is None:
            _DEFAULT_MESH = MyceliumMeshEngine()
        return _DEFAULT_MESH
