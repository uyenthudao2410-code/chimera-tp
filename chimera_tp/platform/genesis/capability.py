"""Measure local capacity without a network lookup. Unknown facts stay unknown."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

from chimera_genesis import TOOLS, cpu_score, linux_tensor

from . import Rejected, fields, label

LEASE_SECONDS = 2.4


def hardware_labels(values):
    fields(values, (), ("power", "net", "disk_tier", "extra_tools"))
    choices = {"power": ("24x7", "daytime", "battery"), "net": ("office", "residential", "vps"),
               "disk_tier": ("nvme_hot", "cold_tb")}
    for name, options in choices.items():
        if name in values and values[name] not in options:
            raise Rejected("invalid_" + name)
    extra = values.get("extra_tools", [])
    if not isinstance(extra, list) or len(extra) > 32 or any(not label(x) for x in extra):
        raise Rejected("invalid_tool_names")
    return dict(values)


def _gpu(os_name, arch):
    import shutil
    import subprocess
    if os_name == "darwin" and arch in {"arm64", "aarch64"}:
        return "metal", None, None
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            proc = subprocess.run(
                [smi, "--query-gpu=compute_cap,memory.total,temperature.gpu", "--format=csv,noheader,nounits"],
                timeout=0.32, capture_output=True, text=True, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if proc.returncode == 0:
                pairs = [row.strip().split(",") for row in proc.stdout.splitlines()]
                cc, mib, temp = max(pairs, key=lambda r: (float(r[0]), float(r[1])))
                return ("cuda_modern" if float(cc) >= 7 else "cuda_old"), round(float(mib) / 1024, 3), (
                    float(temp) if temp.strip().isdecimal() else None)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        return "unknown", None, None
    return "unknown", None, None


class CapabilityProbe:
    def __init__(self, root, labels=None, initial=None):
        self.root = root
        self.labels = hardware_labels(labels or {})
        self.lock = threading.RLock()
        self.static = None
        self.latest = {}
        self.measured = float("-inf")
        self.native = None
        if os.name == "nt":
            from . import windows_probe
            self.native = windows_probe
        elif sys.platform.startswith("linux"):
            from . import linux_probe
            self.native = linux_probe
        self.cpu_times = self.native.times() if self.native else None
        self.thermal_at = float("-inf")
        self.temp_c = None
        if initial is not None:
            self._set_initial(initial)

    def _set_initial(self, values):
        self.static, self.latest, self.cpu_times, self.measured = values
        self.thermal_at = self.measured
        self.temp_c = self.latest["temp_c"]

    def sample(self):
        with self.lock:
            now = time.monotonic()
            if now - self.measured < 0.65:
                return dict(self.latest)
            if self.native is None:
                import psutil
            if self.static is None and sys.platform.startswith("linux"):
                self._set_initial(linux_tensor(self.root, self.labels))
                return dict(self.latest)
            if self.static is None:
                from importlib.util import find_spec

                tools = {**TOOLS, **{k: (k,) for k in self.labels.get("extra_tools", [])}}
                import platform
                import shutil

                from .workers import WorkerGroup
                system, arch = platform.system().lower(), platform.machine().lower()
                pool = WorkerGroup(4, "genesis-capability")
                try:
                    accelerator = pool.submit(_gpu, system, arch)
                    def installed(names):
                        return any(shutil.which(n) for n in names)
                    inventory = {k: pool.submit(installed, names) for k, names in tools.items()}
                    found = sorted(k for k, task in inventory.items() if task.result())
                    gpu, vram, self.temp_c = accelerator.result()
                finally:
                    pool.close()
                disk = self.labels.get("disk_tier", "unknown")
                self.thermal_at = now
                if system == "windows" and "autocad" not in found:
                    from pathlib import Path
                    vendor = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Autodesk"
                    if any(vendor.glob("AutoCAD */accoreconsole.exe")):
                        found.append("autocad")
                self.static = {"os": system, "arch": arch, "cpu_threads": os.cpu_count() or 1,
                               "cpu_score": cpu_score(), "gpu_tier": gpu, "vram_gb": vram,
                               "tools": found, "net": self.labels.get("net", "unknown"),
                               "disk_tier": disk,
                               "sandbox": find_spec("wasmtime") is not None}
            if now - self.thermal_at >= 20:
                self.thermal_at = now
                if self.native and hasattr(self.native, "inventory") and (
                        self.static["gpu_tier"].startswith("cuda") or self.static["gpu_tier"] == "unknown"):
                    _, gpu, vram, self.temp_c = self.native.inventory({}, gpu_timeout=0.65)
                    self.static.update(gpu_tier=gpu, vram_gb=vram)
                elif self.static["gpu_tier"].startswith("cuda"):
                    _, _, self.temp_c = _gpu(self.static["os"], self.static["arch"])
                elif self.native and hasattr(self.native, "temperature"):
                    self.temp_c = self.native.temperature()
                elif self.native is None and hasattr(psutil, "sensors_temperatures"):
                    try:
                        readings = psutil.sensors_temperatures().values()
                        self.temp_c = max((r.current for group in readings for r in group), default=None)
                    except (OSError, NotImplementedError):
                        self.temp_c = None
            power = self.labels.get("power", "unknown")
            if self.native:
                dynamic, self.cpu_times = self.native.sample(self.cpu_times, power)
            else:
                try:
                    battery = psutil.sensors_battery()
                except (AttributeError, OSError, NotImplementedError):
                    battery = None
                if battery and battery.power_plugged is False:
                    power = "battery"
                elif battery and power == "unknown":
                    power = "daytime"
                mem = psutil.virtual_memory()
                dynamic = {"power": power, "uptime_s": max(0, int(time.time() - psutil.boot_time())),
                           "free_ram_gb": round(mem.available / 2**30, 3), "ram_pct": mem.percent,
                           "idle_s": None, "cpu_pct": psutil.cpu_percent(interval=None)}
            self.latest = {**self.static, **dynamic, "temp_c": self.temp_c}
            self.measured = now
            return dict(self.latest)


_FOSSIL_STATIC_KEYS = ("os", "arch", "cpu_threads", "gpu_tier", "vram_gb", "tools", "sandbox", "disk_tier", "power", "net")
_FOSSIL_SNAPSHOT_KEYS = _FOSSIL_STATIC_KEYS + ("cpu_score", "free_ram_gb", "ram_pct", "cpu_pct", "uptime_s", "temp_c")


def _safe_tensor(raw):
    t = dict(raw) if isinstance(raw, dict) else {}
    tools = t.get("tools")
    t["tools"] = list(tools) if isinstance(tools, list) else []
    if not isinstance(t.get("os"), str):
        t["os"] = ""
    if not isinstance(t.get("arch"), str):
        t["arch"] = ""
    return t


class Membership:
    """Receiver-monotonic leases. The hub is a rendezvous preference, never a job lock."""

    def __init__(self, local_key, clock=time.monotonic, fossil_path=None):
        self.local_key = local_key
        self.clock = clock
        self.lock = threading.RLock()
        self.seen = {}
        self.fossil_path = Path(fossil_path) if fossil_path is not None else None
        self.fossils = self._load_fossils()
        self._fossil_saved_at = {}

    def _load_fossils(self):
        if self.fossil_path is None or not self.fossil_path.exists():
            return {}
        try:
            raw = json.loads(self.fossil_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        peers = raw.get("peers") if isinstance(raw, dict) and isinstance(raw.get("peers"), dict) else raw
        if not isinstance(peers, dict):
            return {}
        out = {}
        for key, item in peers.items():
            if not isinstance(key, str) or not isinstance(item, dict):
                continue
            nm = item.get("name")
            if isinstance(nm, str) and nm and len(nm) <= 128:
                out[key] = {
                    "name": nm,
                    "tensor": _safe_tensor(item.get("tensor")),
                    "seen_epoch": float(item.get("seen_epoch") or 0.0),
                }
        return out

    def _persist_fossils_locked(self):
        if self.fossil_path is None:
            return
        try:
            self.fossil_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.fossil_path.with_suffix(".json.tmp")
            payload = {"schema": "chimera.genesis.peer_fossils.v1", "peers": self.fossils}
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            finally:
                os.close(fd)
            os.replace(str(tmp), str(self.fossil_path))
        except OSError:
            pass

    def heard(self, pin, name, tensor, rtt_ms, grant=None):
        if not isinstance(name, str) or not name or len(name) > 128 or not isinstance(tensor, dict):
            raise Rejected("invalid_beacon")
        safe_t = _safe_tensor(tensor)
        with self.lock:
            self.seen[pin["key"]] = {"name": name, "tensor": safe_t, "rtt_ms": round(rtt_ms, 2),
                                     "at": self.clock(), "grant": grant, "pin": dict(pin)}
            if pin.get("ring") == 1:
                snap = _safe_tensor({k: safe_t[k] for k in _FOSSIL_SNAPSHOT_KEYS if k in safe_t})
                prev = self.fossils.get(pin["key"]) or {}
                prev_t = prev.get("tensor") if isinstance(prev.get("tensor"), dict) else {}
                changed = prev.get("name") != name or any(prev_t.get(k) != snap.get(k) for k in _FOSSIL_STATIC_KEYS)
                now_wall = time.time()
                self.fossils[pin["key"]] = {"name": name, "tensor": snap, "seen_epoch": round(now_wall, 1)}
                if changed or (now_wall - self._fossil_saved_at.get(pin["key"], 0.0) >= 60.0):
                    self._fossil_saved_at[pin["key"]] = now_wall
                    self._persist_fossils_locked()

    def rows(self, name, tensor, pins, mode, fallbacks=None):
        rows = [{"id": self.local_key, "name": name, "local": True, "online": True,
                 "ring": {"island": 0, "spore_only": 3}.get(mode, 1), "tensor": _safe_tensor(tensor), "rtt_ms": 0}]
        now = self.clock()
        if mode == "federated":
            with self.lock:
                for pin in pins:
                    if pin["ring"] == 3:
                        continue
                    peer = self.seen.get(pin["key"], {})
                    fresh = peer.get("pin") == pin and now - peer.get("at", -1e12) < LEASE_SECONDS
                    fossil = self.fossils.get(pin["key"]) if pin.get("ring") == 1 else None
                    fb = (fallbacks or {}).get(pin["key"]) if pin.get("ring") == 1 else None
                    resolved_name = (
                        peer.get("name")
                        or (fossil or {}).get("name")
                        or (fb or {}).get("name")
                        or pin["key"][:12]
                    )
                    raw_tensor = (
                        peer.get("tensor")
                        or (fossil or {}).get("tensor")
                        or (fb or {}).get("tensor")
                        or {}
                    )
                    rows.append({"id": pin["key"], "name": resolved_name,
                                 "local": False, "online": fresh, "ring": pin["ring"],
                                 "project": pin["project"], "tensor": _safe_tensor(raw_tensor),
                                 "rtt_ms": peer.get("rtt_ms"), "grant": peer.get("grant") if fresh else None})
        return rows

    @staticmethod
    def elect(rows):
        live = [n for n in rows if n["online"] and (n["local"] or n["ring"] == 1)]
        def priority(n):
            t = n["tensor"]
            return (t.get("power") == "battery", t.get("power") != "24x7",
                    -(int(t.get("uptime_s") or 0) // 60), n["id"])
        elected = sorted(live, key=priority)
        total = sum(n["online"] for n in rows)
        return {"shape": "island" if total == 1 else "p2p" if total == 2 else "mesh",
                "primary": elected[0]["id"] if len(rows) >= 3 else None,
                "standby": elected[1]["id"] if len(rows) >= 3 and len(elected) > 1 else None}
