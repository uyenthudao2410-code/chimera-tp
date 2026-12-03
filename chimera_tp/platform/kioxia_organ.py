"""CHIMERA KIOXIA-64G PHYSICAL ORGAN — 6-Organ Hardware Extension for `svhome`.

Turns a USB 3.0 (5 Gbps) Kioxia 64GB flash drive (`/mnt/chimera-organ`, ext4 noatime,nofail)
into six NAND-friendly, zero-local-LLM, < 50 MiB RSS biological organs for the CHIMERA entity:

  1. SovereignPresenceSensor  — 2-of-2 hardware split-key (SSD share XOR USB share + VID:PID/iSerial)
                                with instant udev Dead-Man Switch (`lock_deadman` -> RAM zeroize).
  2. NeocortexMmapSlabStore   — Read-only mmap 10,000-bit Kanerva VSA slabs (1,250 B/engram;
                                50 GB = up to 40M vectors; C11 AVX2 Hamming scan; 0 MB Python heap).
  3. KnowledgeCartridgeRack   — WORM read-only domain cartridges (SQLite FTS5 + mmap VSA + optional
                                SquashFS) for legal corpora, AutoCAD specs, and 20+ repo symbol graphs.
  4. DarwinGeneBank           — Immutable genome fossil archive + Negative VSA Repeller museum for
                                < 1s time-travel rollback and catastrophic-forgetting immunity.
  5. MerkleBlackBoxRecorder   — Tamper-evident BLAKE2s Merkle-chained Zstd/zlib flight recorder
                                across Win #1, svhome, and Win #3 (sequential batched append).
  6. HoloShard3 & SporeKit    — Real GF(256) (K=2,N=3) physical cold shard, DNA-Vault snapshots,
                                systemd service backup, and self-contained Portable Living Spore.

All writes are strictly sequential / batched (NREM nocturnal flush or explicit trigger) to preserve
TLC NAND endurance for 10+ years while exploiting USB 3.0 read bandwidth + Linux page cache.
"""

from __future__ import annotations

import base64
import ctypes
import gc
import hashlib
import heapq
import hmac
import json
import mmap
import os
import platform
import re
import shutil
import sqlite3
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..holo_backup import SHARD_COEFFS, reconstruct_secret_gf256_2of3, split_secret_gf256_2of3
from ..vsa_memory_service import VSA_BITS, VSA_BYTES, encode_text_10k
from ..native import v12_native_caps, vsa_hamming, vsa_hamming_batch_fast

DEFAULT_ORGAN_ROOT = Path(os.environ.get("CHIMERA_ORGAN_ROOT", "/mnt/chimera-organ"))
DEFAULT_RESCUE_ROOT = Path(os.environ.get("CHIMERA_RESCUE_ROOT", "/mnt/chimera-rescue"))
DEFAULT_SSD_SHARE_PATH = Path(
    os.environ.get("CHIMERA_SOVEREIGN_SSD_SHARE", str(Path.home() / ".chimera" / "sovereign_ssd_share.key"))
)

_SLAB_MAGIC = b"CHNC1"
_SLAB_HEADER_FMT = "<5sIH"  # magic(5) + count(uint32) + vsa_bytes(uint16) = 11 bytes
_SLAB_HEADER_SIZE = struct.calcsize(_SLAB_HEADER_FMT)
_IDX_ENTRY_FMT = "<QI"  # offset(uint64) + length(uint32) = 12 bytes
_IDX_ENTRY_SIZE = struct.calcsize(_IDX_ENTRY_FMT)

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SECRET_REDACT_RE = re.compile(
    r"(?:(?:api[_-]?key|token|secret|password|authorization|bearer)\s*[:=]\s*['\"]?[A-Za-z0-9_./+=-]{8,}|"
    r"sk-[A-Za-z0-9_-]{16,}|GOCSPX-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,})",
    re.IGNORECASE,
)

_CARTRIDGE_SKIP_DIRS = frozenset({
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
    "target", "bin", "obj", ".next", ".nuxt", ".cache", ".pytest_cache",
    "coverage", "TestResults", ".idea", ".vs", "data",
})

_DEFAULT_CARTRIDGE_EXTS = frozenset({
    ".py", ".js", ".mjs", ".ts", ".tsx", ".cs", ".go", ".rs", ".md",
    ".txt", ".json", ".toml", ".yaml", ".yml", ".sql", ".ps1", ".sh", ".lsp",
})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_slug(name: str, fallback: str = "default") -> str:
    clean = _SAFE_NAME_RE.sub("_", str(name or "").strip()).strip("._-")
    return clean[:64] if clean else fallback


def _blake2s_hex(data: bytes) -> str:
    return hashlib.blake2s(data, digest_size=32).hexdigest()


_EMAIL_REDACT_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_NONLOOP_IP_RE = re.compile(
    r"\b(?:192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3})\b"
)


def _scrub_text(text: str, max_len: int = 2400) -> str:
    s = _SECRET_REDACT_RE.sub("[REDACTED]", str(text or ""))
    s = _EMAIL_REDACT_RE.sub("[REDACTED_EMAIL]", s)
    s = _NONLOOP_IP_RE.sub("[REDACTED_IP]", s)
    return s[:max_len]


def _release_heap_memory() -> None:
    """Return freed Python/jemalloc/glibc pages to OS (instant MADV_DONTNEED via jemalloc when loaded)."""
    try:
        from .zygote_worker import purge_process_memory

        purge_process_memory(aggressive=False)
        return
    except Exception:
        pass
    gc.collect()
    if os.name == "posix":
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass


def _atomic_write_bytes(path: Path, data: bytes, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{time.time_ns()}")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None and os.name != "nt":
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _compress_payload(raw: bytes) -> tuple[str, bytes]:
    """Compress with zstd CLI if available (fast + high ratio), else stdlib zlib."""
    zstd_bin = shutil.which("zstd")
    if zstd_bin and len(raw) >= 512:
        try:
            proc = subprocess.run(
                [zstd_bin, "-3", "-q", "--stdout"],
                input=raw,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=True,
            )
            if proc.stdout:
                return "zstd", proc.stdout
        except Exception:
            pass
    return "zlib", zlib.compress(raw, level=6)


def _decompress_payload(codec: str, blob: bytes) -> bytes:
    if codec == "zstd":
        zstd_bin = shutil.which("zstd")
        if zstd_bin:
            proc = subprocess.run(
                [zstd_bin, "-d", "-q", "--stdout"],
                input=blob,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=True,
            )
            return proc.stdout
        raise RuntimeError("zstd binary unavailable to decompress zstd block")
    if codec == "zlib":
        return zlib.decompress(blob)
    return blob


def _secure_unlink(path: Path) -> bool:
    """Overwrite file bytes with zeros and unlink (used to eliminate collocated GF(256) Shard #2)."""
    try:
        if not path.is_file():
            return False
        sz = path.stat().st_size
        if sz > 0:
            with open(path, "r+b") as f:
                f.seek(0)
                f.write(b"\x00" * sz)
                f.flush()
                os.fsync(f.fileno())
        path.unlink()
        return True
    except OSError:
        return False


def _local_rss_mib() -> float:
    """Zero-spawn RSS MiB reader for Law 2 (< 80 MiB) fleet telemetry."""
    if os.name == "posix":
        try:
            for line in Path("/proc/self/status").read_text(encoding="ascii", errors="ignore").splitlines():
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024.0, 1)
        except OSError:
            pass
    elif os.name == "nt":
        try:
            class _PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_uint32),
                    ("PageFaultCount", ctypes.c_uint32),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]
            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            k32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
            psapi.GetProcessMemoryInfo.restype = ctypes.c_int
            hproc = k32.GetCurrentProcess()
            if psapi.GetProcessMemoryInfo(hproc, ctypes.byref(pmc), pmc.cb):
                return round(pmc.WorkingSetSize / (1024.0 * 1024.0), 1)
        except Exception:
            pass
    return 0.0


def _mesh_peers_and_headers(role_filter: str | None = None) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Read peers + X-Chimera-Peer-Auth headers from existing MyceliumMesh without hardcoding IPs."""
    peers_out: list[dict[str, Any]] = []
    headers: dict[str, str] = {}
    env_url = os.environ.get("CHIMERA_ORGAN_PEER_URL", "").strip().rstrip("/")
    env_tok = os.environ.get("CHIMERA_PEER_AUTH", "").strip()
    if env_tok:
        headers["X-Chimera-Peer-Auth"] = env_tok
    if env_url:
        peers_out.append({"name": "env-organ-hub", "role": "hub", "endpoints": [env_url]})
    try:
        from .mycelium_mesh import get_mycelium_mesh

        mm = get_mycelium_mesh()
        if not headers:
            headers.update(mm._auth_headers())
        for p in mm.list_peers():
            if role_filter and str(p.get("role") or "").lower() != role_filter.lower():
                continue
            eps = [str(e).rstrip("/") for e in (p.get("endpoints") or []) if str(e).startswith("http")]
            if eps:
                peers_out.append({
                    "name": str(p.get("name") or "peer"),
                    "role": str(p.get("role") or "peer"),
                    "endpoints": eps,
                })
    except Exception:
        pass
    return peers_out, headers


def _peer_call_json(
    endpoints: list[str],
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout_s: float = 1.5,
) -> tuple[bool, dict[str, Any], float]:
    """Fail-open JSON RPC over Mycelium endpoints (tries endpoints in order; never exposes raw IPs)."""
    t0 = time.perf_counter()
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = dict(headers or {})
    if body is not None:
        req_headers["Content-Type"] = "application/json"
    last_err = "unreachable"
    for ep in endpoints:
        url = f"{ep.rstrip('/')}{path}"
        req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                data = json.loads(raw) if raw.strip() else {"ok": True}
                return True, data, round((time.perf_counter() - t0) * 1000.0, 2)
        except urllib.error.HTTPError as he:
            try:
                err_body = json.loads(he.read().decode("utf-8", errors="replace"))
            except Exception:
                err_body = {"ok": False, "error": f"http_{he.code}"}
            err_body.setdefault("status", he.code)
            return False, err_body, round((time.perf_counter() - t0) * 1000.0, 2)
        except Exception as exc:
            last_err = type(exc).__name__
            continue
    return False, {"ok": False, "error": last_err}, round((time.perf_counter() - t0) * 1000.0, 2)


def _discover_local_core_files() -> dict[str, Path]:
    """Locate core CHIMERA & TQuota files on Win #1, svhome, or Win #3 for 3-Node Drift Sentinel."""
    pkg_root = Path(__file__).resolve().parents[1]
    found: dict[str, Path] = {}
    for rel in (
        "platform/kioxia_organ.py",
        "platform/substrate.py",
        "platform/noosphere_organism.py",
        "omega_spine/streamable_mcp.py",
    ):
        cand = pkg_root / rel
        if cand.is_file():
            found[f"chimera_tp/{rel}"] = cand

    tq_roots = [
        Path.home() / "DEV" / "Tqouta" / "local-relay",
        Path("E:/DEV/Chung/.ch-relay/local-relay"),
        Path("E:/Github/Tqouta/local-relay"),
    ]
    for tq in tq_roots:
        if (tq / "src").is_dir():
            for rel in ("src/gemini-prism.js", "src/gemini-native-gateway.js"):
                cand = tq / rel
                if cand.is_file():
                    found[f"tquota/{rel}"] = cand
            break
    return found


def _detect_usb_identity_linux(mount_path: Path) -> dict[str, Any]:
    """Read real USB VID/PID/iSerial/device for a Linux mount point via /proc/mounts + udevadm."""
    info: dict[str, Any] = {
        "mounted": False,
        "device": None,
        "fstype": None,
        "vendor_id": None,
        "model_id": None,
        "serial": None,
        "model": None,
        "removable": None,
        "total_bytes": 0,
        "free_bytes": 0,
    }
    if not mount_path.exists():
        return info
    try:
        usage = shutil.disk_usage(mount_path)
        info["total_bytes"] = int(usage.total)
        info["free_bytes"] = int(usage.free)
    except OSError:
        pass

    if platform.system() != "Linux":
        info["mounted"] = mount_path.is_dir()
        return info

    target_str = str(mount_path.resolve())
    dev_path = None
    fstype = None
    try:
        with open("/proc/mounts", "r", encoding="utf-8", errors="ignore") as f:
            best_len = -1
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                dev, mnt, fs = parts[0], parts[1], parts[2]
                if target_str == mnt or target_str.startswith(mnt.rstrip("/") + "/"):
                    if len(mnt) > best_len:
                        best_len = len(mnt)
                        dev_path = dev
                        fstype = fs
    except OSError:
        pass

    info["device"] = dev_path
    info["fstype"] = fstype
    info["mounted"] = bool(dev_path and dev_path.startswith("/dev/") and fstype not in ("autofs", None))
    if not info["mounted"] or not dev_path:
        return info

    # Resolve parent block device (e.g. /dev/sdb2 -> sdb)
    base_dev = re.sub(r"p?\d+$", "", Path(dev_path).name)
    rem_file = Path(f"/sys/block/{base_dev}/removable")
    if rem_file.exists():
        try:
            info["removable"] = rem_file.read_text(encoding="utf-8").strip() == "1"
        except OSError:
            pass

    udevadm = shutil.which("udevadm")
    if udevadm:
        try:
            out = subprocess.check_output(
                [udevadm, "info", "--query=property", f"--name=/dev/{base_dev}"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            props: dict[str, str] = {}
            for line in out.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    props[k.strip()] = v.strip()
            info["vendor_id"] = props.get("ID_VENDOR_ID")
            info["model_id"] = props.get("ID_MODEL_ID")
            info["serial"] = props.get("ID_SERIAL_SHORT") or props.get("ID_SERIAL")
            info["model"] = props.get("ID_MODEL")
        except Exception:
            pass
    return info


# ---------------------------------------------------------------------------
# Organ 1 — Sovereign Hardware Presence Sensor & 2-of-2 Split-Key Dead-Man Switch
# ---------------------------------------------------------------------------

class SovereignPresenceSensor:
    """Binds CHIMERA Sovereign Vault authority to physical USB hardware presence."""

    def __init__(
        self,
        organ_root: Path = DEFAULT_ORGAN_ROOT,
        ssd_share_path: Path = DEFAULT_SSD_SHARE_PATH,
        require_usb_block: bool = True,
    ) -> None:
        self.organ_root = Path(organ_root)
        self.ssd_share_path = Path(ssd_share_path)
        self.require_usb_block = require_usb_block
        self._lock = threading.Lock()
        self._master_key: bytearray | None = None
        self._key_fingerprint: str | None = None
        self._state: str = "HIBERNATION_LOCKED"
        self._last_transition_at: float = time.time()
        self._last_reason: str = "init"
        self._hw_identity: dict[str, Any] = {}

    @property
    def key_dir(self) -> Path:
        return self.organ_root / ".sovereign-key"

    @property
    def usb_share_path(self) -> Path:
        return self.key_dir / "usb_share.key"

    @property
    def identity_path(self) -> Path:
        return self.key_dir / "organ_identity.json"

    def _zeroize_locked(self) -> None:
        if self._master_key is not None:
            for i in range(len(self._master_key)):
                self._master_key[i] = 0
            self._master_key = None
        self._key_fingerprint = None

    def initialize_split_key(self) -> dict[str, Any]:
        """Create 2-of-2 split key shares (SSD share + USB share) if missing and unlock."""
        hw = _detect_usb_identity_linux(self.organ_root)
        if not self.organ_root.exists():
            return {"ok": False, "error": f"organ_root_missing:{self.organ_root}"}
        self.key_dir.mkdir(parents=True, exist_ok=True)
        self.ssd_share_path.parent.mkdir(parents=True, exist_ok=True)
        created = False
        if not self.ssd_share_path.exists() or not self.usb_share_path.exists():
            _atomic_write_bytes(self.ssd_share_path, os.urandom(32), mode=0o600)
            _atomic_write_bytes(self.usb_share_path, os.urandom(32), mode=0o600)
            created = True
        ident = {
            "version": 1,
            "bound_at": _utc_now(),
            "vendor_id": hw.get("vendor_id"),
            "model_id": hw.get("model_id"),
            "serial": hw.get("serial"),
            "model": hw.get("model"),
            "host": platform.node(),
        }
        if not self.identity_path.exists():
            _atomic_write_bytes(self.identity_path, json.dumps(ident, indent=2).encode("utf-8"), mode=0o600)
        res = self.unlock(reason="initialize_split_key")
        res["created_shares"] = created
        return res

    def unlock(self, *, reason: str = "probe") -> dict[str, Any]:
        with self._lock:
            hw = _detect_usb_identity_linux(self.organ_root)
            self._hw_identity = hw
            if not self.organ_root.exists():
                self._zeroize_locked()
                self._state = "HIBERNATION_LOCKED"
                self._last_reason = "organ_unmounted"
                self._last_transition_at = time.time()
                return {"ok": False, "state": self._state, "reason": self._last_reason}

            if self.require_usb_block and platform.system() == "Linux":
                if not hw.get("mounted") or hw.get("removable") is False:
                    self._zeroize_locked()
                    self._state = "HIBERNATION_LOCKED"
                    self._last_reason = "not_removable_usb_mount"
                    self._last_transition_at = time.time()
                    return {"ok": False, "state": self._state, "reason": self._last_reason}

            if not (self.ssd_share_path.exists() and self.usb_share_path.exists()):
                self._zeroize_locked()
                self._state = "UNINITIALIZED"
                self._last_reason = "missing_split_shares"
                self._last_transition_at = time.time()
                return {"ok": False, "state": self._state, "reason": self._last_reason}

            # Verify bound hardware serial if recorded
            if self.identity_path.exists():
                try:
                    bound = json.loads(self.identity_path.read_text(encoding="utf-8"))
                    bound_serial = bound.get("serial")
                    if bound_serial and hw.get("serial") and bound_serial != hw.get("serial"):
                        self._zeroize_locked()
                        self._state = "HIBERNATION_LOCKED"
                        self._last_reason = "usb_serial_mismatch"
                        self._last_transition_at = time.time()
                        return {"ok": False, "state": self._state, "reason": self._last_reason}
                except Exception:
                    pass

            s_ssd = self.ssd_share_path.read_bytes()
            s_usb = self.usb_share_path.read_bytes()
            if len(s_ssd) != 32 or len(s_usb) != 32:
                self._zeroize_locked()
                self._state = "HIBERNATION_LOCKED"
                self._last_reason = "invalid_share_length"
                self._last_transition_at = time.time()
                return {"ok": False, "state": self._state, "reason": self._last_reason}

            xored = bytes(a ^ b for a, b in zip(s_ssd, s_usb))
            salt = str(hw.get("serial") or "portable").encode("utf-8")
            derived = hashlib.blake2s(xored + b"|CHIMERA-SOVEREIGN-V1|" + salt, digest_size=32).digest()
            self._zeroize_locked()
            self._master_key = bytearray(derived)
            self._key_fingerprint = hashlib.sha256(derived).hexdigest()[:16]
            self._state = "SOVEREIGN_AWAKE"
            self._last_reason = reason
            self._last_transition_at = time.time()
            return {
                "ok": True,
                "state": self._state,
                "key_fingerprint": self._key_fingerprint,
                "serial_tail": str(hw.get("serial") or "")[-6:] or None,
                "reason": reason,
            }

    def lock_deadman(self, *, reason: str = "udev_remove") -> dict[str, Any]:
        """Instant Dead-Man Switch: zeroize RAM sovereign key when USB is unplugged."""
        with self._lock:
            self._zeroize_locked()
            self._state = "HIBERNATION_LOCKED"
            self._last_reason = reason
            self._last_transition_at = time.time()
            return {
                "ok": True,
                "state": self._state,
                "zeroized": True,
                "reason": reason,
            }

    def derive_subkey(self, purpose: str) -> bytes | None:
        with self._lock:
            if self._master_key is None:
                return None
            return hashlib.blake2s(bytes(self._master_key) + b"|" + purpose.encode("utf-8"), digest_size=32).digest()

    def is_readonly_frozen(self) -> bool:
        """True when 2-of-2 split-key was provisioned on SSD but USB is currently locked/absent."""
        with self._lock:
            return self.ssd_share_path.exists() and self._master_key is None

    @property
    def latest_seal_path(self) -> Path:
        return self.organ_root / "holo-shard3" / "latest_release_seal.json"

    def sign_release_seal(
        self,
        file_hashes: dict[str, str],
        *,
        label: str = "trinity_release",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Hardware-attested HMAC-BLAKE2s Release Seal (requires physical USB SOVEREIGN_AWAKE)."""
        subkey = self.derive_subkey("release_seal_v1")
        if subkey is None:
            return {
                "ok": False,
                "status": 423,
                "error": "sovereign_readonly_freeze",
                "state": self._state,
                "detail": "Physical Kioxia USB must be plugged in and SOVEREIGN_AWAKE to sign a release seal.",
            }
        clean_hashes = {str(k): str(v).lower() for k, v in sorted((file_hashes or {}).items())}
        manifest_bytes = json.dumps(clean_hashes, sort_keys=True, separators=(",", ":")).encode("utf-8")
        manifest_blake2s = _blake2s_hex(manifest_bytes)
        seal_id = f"seal_{_safe_slug(label)}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
        payload_obj = {
            "version": 1,
            "seal_id": seal_id,
            "label": _safe_slug(label, "trinity_release"),
            "ts": _utc_now(),
            "signer_node": platform.node(),
            "key_fingerprint": self._key_fingerprint,
            "usb_serial_tail": str((self._hw_identity or {}).get("serial") or "")[-6:] or None,
            "file_count": len(clean_hashes),
            "manifest_blake2s": manifest_blake2s,
            "file_hashes": clean_hashes,
            "metadata": metadata or {},
        }
        canonical = json.dumps(payload_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
        sig = hmac.new(subkey, canonical, hashlib.blake2s).hexdigest()
        seal = {**payload_obj, "alg": "HMAC-BLAKE2s-256", "signature": sig}
        if self.organ_root.exists():
            try:
                _atomic_write_bytes(self.latest_seal_path, json.dumps(seal, indent=2).encode("utf-8"))
            except OSError:
                pass
        return {"ok": True, "seal": seal}

    def verify_release_seal(self, seal: dict[str, Any]) -> dict[str, Any]:
        """Constant-time verification of a hardware-attested Release Seal."""
        if not isinstance(seal, dict) or not seal.get("signature"):
            return {"ok": False, "verified": False, "reason": "missing_seal_or_signature"}
        subkey = self.derive_subkey("release_seal_v1")
        if subkey is None:
            return {
                "ok": False,
                "verified": False,
                "status": 423,
                "reason": "sovereign_readonly_freeze",
            }
        file_hashes = seal.get("file_hashes") if isinstance(seal.get("file_hashes"), dict) else {}
        clean_hashes = {str(k): str(v).lower() for k, v in sorted(file_hashes.items())}
        recomputed_mb = _blake2s_hex(
            json.dumps(clean_hashes, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        if recomputed_mb != str(seal.get("manifest_blake2s") or ""):
            return {
                "ok": True,
                "verified": False,
                "seal_id": seal.get("seal_id"),
                "reason": "manifest_hash_mismatch",
            }
        payload_obj = {k: v for k, v in seal.items() if k not in ("alg", "signature")}
        canonical = json.dumps(payload_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
        expected_sig = hmac.new(subkey, canonical, hashlib.blake2s).hexdigest()
        ok_sig = hmac.compare_digest(expected_sig, str(seal.get("signature") or ""))
        return {
            "ok": True,
            "verified": ok_sig,
            "seal_id": seal.get("seal_id"),
            "label": seal.get("label"),
            "key_fingerprint": self._key_fingerprint,
            "file_count": len(clean_hashes),
            "reason": "valid_hardware_seal" if ok_sig else "hmac_signature_mismatch",
        }

    def latest_release_seal(self) -> dict[str, Any]:
        if not self.latest_seal_path.exists():
            return {"ok": False, "error": "no_release_seal_yet"}
        try:
            return {"ok": True, "seal": json.loads(self.latest_seal_path.read_text(encoding="utf-8"))}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def status(self) -> dict[str, Any]:
        with self._lock:
            hw = _detect_usb_identity_linux(self.organ_root)
            self._hw_identity = hw
            # Auto-lock if physical USB disappeared without udev notice
            if self._state == "SOVEREIGN_AWAKE" and not self.usb_share_path.exists():
                self._zeroize_locked()
                self._state = "HIBERNATION_LOCKED"
                self._last_reason = "usb_share_disappeared"
                self._last_transition_at = time.time()
            return {
                "state": self._state,
                "unlocked": self._master_key is not None,
                "readonly_frozen": self.ssd_share_path.exists() and self._master_key is None,
                "key_fingerprint": self._key_fingerprint,
                "organ_root": str(self.organ_root),
                "mounted": bool(hw.get("mounted")),
                "device": hw.get("device"),
                "fstype": hw.get("fstype"),
                "vendor_id": hw.get("vendor_id"),
                "model_id": hw.get("model_id"),
                "model": hw.get("model"),
                "serial_tail": str(hw.get("serial") or "")[-6:] or None,
                "removable": hw.get("removable"),
                "total_gb": round(hw.get("total_bytes", 0) / (1024**3), 2),
                "free_gb": round(hw.get("free_bytes", 0) / (1024**3), 2),
                "last_reason": self._last_reason,
                "last_transition_at": self._last_transition_at,
            }


# ---------------------------------------------------------------------------
# Organ 2 — Neocortex-50G (Zero-RAM mmap 10,000-bit Kanerva VSA Slab Store)
# ---------------------------------------------------------------------------

class NeocortexMmapSlabStore:
    """Contiguous read-only mmap VSA slabs (1,250 B/engram; 50 GB ≈ 40M hypervectors)."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._lock = threading.Lock()
        self._queries = 0
        self._last_recall_ms = 0.0

    @property
    def manifest_path(self) -> Path:
        return self.root / "neocortex_manifest.json"

    def _load_manifest(self) -> dict[str, Any]:
        if self.manifest_path.exists():
            try:
                return json.loads(self.manifest_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"version": 1, "total_engrams": 0, "slabs": [], "seen_hashes": {}}

    def _save_manifest(self, manifest: dict[str, Any]) -> None:
        # Cap seen_hashes size cleanly if enormous
        if len(manifest.get("seen_hashes", {})) > 250_000:
            items = list(manifest["seen_hashes"].items())[-200_000:]
            manifest["seen_hashes"] = dict(items)
        _atomic_write_bytes(self.manifest_path, json.dumps(manifest, separators=(",", ":")).encode("utf-8"))

    def write_slab(self, items: list[dict[str, Any]], *, slab_tag: str = "nrem") -> dict[str, Any]:
        """Batch-write deduplicated 10,000-bit engrams sequentially into 1 immutable slab."""
        t0 = time.perf_counter()
        self.root.mkdir(parents=True, exist_ok=True)
        with self._lock:
            manifest = self._load_manifest()
            seen: dict[str, str] = manifest.setdefault("seen_hashes", {})

            accepted: list[tuple[bytes, dict[str, Any]]] = []
            skipped = 0
            for raw in items:
                if not isinstance(raw, dict):
                    continue
                item_id = str(raw.get("item_id") or "").strip()
                text = _scrub_text(str(raw.get("text") or ""), 2200).strip()
                if not text:
                    continue
                domain = _safe_slug(str(raw.get("domain") or "general"), "general")
                if not item_id:
                    item_id = f"{domain}:{_blake2s_hex(text.encode('utf-8'))[:16]}"
                digest = _blake2s_hex(f"{domain}|{text}".encode("utf-8"))[:20]
                if seen.get(item_id) == digest:
                    skipped += 1
                    continue
                vec = raw.get("vsa_blob")
                if isinstance(vec, (bytes, bytearray)) and len(vec) >= VSA_BYTES:
                    vec_bytes = bytes(vec[:VSA_BYTES])
                else:
                    vec_bytes = encode_text_10k(f"{domain} {text}")
                meta = {
                    "item_id": item_id,
                    "domain": domain,
                    "text": text[:1600],
                    "reward": round(float(raw.get("reward", 0.5)), 4),
                    "source": str(raw.get("source") or slab_tag)[:64],
                    "ts": float(raw.get("ts") or time.time()),
                }
                accepted.append((vec_bytes, meta))
                seen[item_id] = digest

            if not accepted:
                return {
                    "ok": True,
                    "written": 0,
                    "skipped_unchanged": skipped,
                    "total_engrams": manifest.get("total_engrams", 0),
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }

            slab_id = f"{_safe_slug(slab_tag)}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{len(manifest.get('slabs', [])) + 1:04d}"
            slab_file = self.root / f"{slab_id}.vsa.slab"
            meta_file = self.root / f"{slab_id}.meta.jsonl"
            idx_file = self.root / f"{slab_id}.idx"

            vec_buf = bytearray(struct.pack(_SLAB_HEADER_FMT, _SLAB_MAGIC, len(accepted), VSA_BYTES))
            meta_buf = bytearray()
            idx_buf = bytearray()
            for vec_bytes, meta in accepted:
                vec_buf.extend(vec_bytes)
                line = (json.dumps(meta, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                idx_buf.extend(struct.pack(_IDX_ENTRY_FMT, len(meta_buf), len(line)))
                meta_buf.extend(line)

            _atomic_write_bytes(slab_file, bytes(vec_buf))
            _atomic_write_bytes(meta_file, bytes(meta_buf))
            _atomic_write_bytes(idx_file, bytes(idx_buf))

            slab_rec = {
                "slab_id": slab_id,
                "count": len(accepted),
                "slab_bytes": len(vec_buf),
                "meta_bytes": len(meta_buf),
                "blake2s": _blake2s_hex(bytes(vec_buf))[:24],
                "created_at": _utc_now(),
                "tag": slab_tag,
            }
            manifest.setdefault("slabs", []).append(slab_rec)
            manifest["total_engrams"] = sum(int(s.get("count", 0)) for s in manifest["slabs"])
            self._save_manifest(manifest)

            res = {
                "ok": True,
                "slab_id": slab_id,
                "written": len(accepted),
                "skipped_unchanged": skipped,
                "slab_bytes": len(vec_buf),
                "meta_bytes": len(meta_buf),
                "total_engrams": manifest["total_engrams"],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
            del vec_buf, meta_buf, idx_buf, accepted
            _release_heap_memory()
            return res

    def recall(
        self,
        query: str,
        *,
        top_k: int = 8,
        domain: str | None = None,
        min_similarity: float = 0.505,
    ) -> dict[str, Any]:
        """Zero-heap mmap Hamming recall across all immutable Neocortex slabs."""
        t0 = time.perf_counter()
        q_vec = encode_text_10k(f"{domain} {query}" if domain else query)
        k = max(1, min(64, int(top_k)))
        domain_filter = _safe_slug(domain) if domain else None
        scanned = 0
        slabs_scanned = 0
        heap: list[tuple[float, str, int]] = []  # (sim, slab_id, row_idx)

        if not self.root.exists():
            return {"ok": True, "hits": [], "scanned": 0, "slabs_scanned": 0, "elapsed_ms": 0.0}

        for slab_path in sorted(self.root.glob("*.vsa.slab")):
            slab_id = slab_path.name[:-len(".vsa.slab")]
            try:
                sz = slab_path.stat().st_size
                if sz < _SLAB_HEADER_SIZE + VSA_BYTES:
                    continue
                with open(slab_path, "rb") as f:
                    with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                        magic, count, vbytes = struct.unpack_from(_SLAB_HEADER_FMT, mm, 0)
                        if magic != _SLAB_MAGIC or vbytes != VSA_BYTES:
                            continue
                        slabs_scanned += 1
                        mv = memoryview(mm)
                        try:
                            max_rows = min(count, (sz - _SLAB_HEADER_SIZE) // VSA_BYTES)
                            chunk_rows = 4096
                            row_base = 0
                            while row_base < max_rows:
                                n_chunk = min(chunk_rows, max_rows - row_base)
                                byte_start = _SLAB_HEADER_SIZE + row_base * VSA_BYTES
                                byte_end = byte_start + n_chunk * VSA_BYTES
                                try:
                                    dists = vsa_hamming_batch_fast(
                                        q_vec, mv[byte_start:byte_end], n_chunk, bytes_per_row=VSA_BYTES
                                    )
                                except Exception:
                                    dists = [
                                        vsa_hamming(
                                            q_vec,
                                            mv[byte_start + j * VSA_BYTES : byte_start + (j + 1) * VSA_BYTES],
                                        )
                                        for j in range(n_chunk)
                                    ]
                                scanned += n_chunk
                                inv_bits = 1.0 / float(VSA_BITS)
                                for j, dist in enumerate(dists):
                                    sim = 1.0 - (dist * inv_bits)
                                    if sim >= min_similarity:
                                        entry = (sim, slab_id, row_base + j)
                                        if len(heap) < k * 3:
                                            heapq.heappush(heap, entry)
                                        elif sim > heap[0][0]:
                                            heapq.heapreplace(heap, entry)
                                row_base += n_chunk
                        finally:
                            mv.release()
            except OSError:
                continue

        # Fetch metadata ONLY for top candidates via O(1) .idx seek
        ranked = sorted(heap, key=lambda x: x[0], reverse=True)
        hits: list[dict[str, Any]] = []
        open_cache: dict[str, tuple[Any, Any]] = {}
        try:
            for sim, slab_id, idx in ranked:
                if len(hits) >= k:
                    break
                if slab_id not in open_cache:
                    idx_p = self.root / f"{slab_id}.idx"
                    meta_p = self.root / f"{slab_id}.meta.jsonl"
                    if not (idx_p.exists() and meta_p.exists()):
                        continue
                    open_cache[slab_id] = (open(idx_p, "rb"), open(meta_p, "rb"))
                fi, fm = open_cache[slab_id]
                fi.seek(idx * _IDX_ENTRY_SIZE)
                raw_idx = fi.read(_IDX_ENTRY_SIZE)
                if len(raw_idx) != _IDX_ENTRY_SIZE:
                    continue
                m_off, m_len = struct.unpack(_IDX_ENTRY_FMT, raw_idx)
                fm.seek(m_off)
                meta_obj = json.loads(fm.read(m_len).decode("utf-8"))
                if domain_filter and meta_obj.get("domain") != domain_filter:
                    continue
                meta_obj["similarity"] = round(sim, 4)
                meta_obj["slab_id"] = slab_id
                hits.append(meta_obj)
        finally:
            for fi, fm in open_cache.values():
                fi.close()
                fm.close()

        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        with self._lock:
            self._queries += 1
            self._last_recall_ms = ms
        caps = v12_native_caps()
        return {
            "ok": True,
            "hits": hits,
            "scanned": scanned,
            "slabs_scanned": slabs_scanned,
            "backend": "c11_avx2_mmap" if caps.get("vsa_hamming") else "python_mmap",
            "elapsed_ms": ms,
        }

    def status(self) -> dict[str, Any]:
        manifest = self._load_manifest() if self.root.exists() else {"total_engrams": 0, "slabs": []}
        slabs = manifest.get("slabs", [])
        total_bytes = sum(int(s.get("slab_bytes", 0)) + int(s.get("meta_bytes", 0)) for s in slabs)
        return {
            "root": str(self.root),
            "slab_count": len(slabs),
            "total_engrams": int(manifest.get("total_engrams", 0)),
            "disk_mb": round(total_bytes / (1024 * 1024), 2),
            "max_capacity_engrams_50gb": int((50 * 1024**3) // VSA_BYTES),
            "queries_served": self._queries,
            "last_recall_ms": self._last_recall_ms,
        }


# ---------------------------------------------------------------------------
# Organ 3 — Knowledge Cartridge Rack (WORM FTS5 + mmap VSA + optional SquashFS)
# ---------------------------------------------------------------------------

class KnowledgeCartridgeRack:
    """Read-only domain Knowledge Cartridges stored off-SSD on USB 3.0."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def build_cartridge(
        self,
        name: str,
        source_dirs: list[str | Path],
        *,
        extensions: set[str] | None = None,
        max_files: int = 2500,
        max_file_bytes: int = 256_000,
        chunk_chars: int = 1200,
        build_squashfs: bool = False,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        slug = _safe_slug(name, "knowledge")
        cart_dir = self.root / slug
        cart_dir.mkdir(parents=True, exist_ok=True)
        exts = extensions or _DEFAULT_CARTRIDGE_EXTS

        chunks: list[dict[str, Any]] = []
        files_indexed = 0
        bytes_indexed = 0

        for src_raw in source_dirs:
            src = Path(src_raw)
            if not src.exists():
                continue
            for root_dir, dirnames, filenames in os.walk(src):
                dirnames[:] = [d for d in dirnames if d not in _CARTRIDGE_SKIP_DIRS and not d.startswith(".")]
                for fn in filenames:
                    if files_indexed >= max_files:
                        break
                    p = Path(root_dir) / fn
                    if p.suffix.lower() not in exts:
                        continue
                    try:
                        st = p.stat()
                        if st.st_size <= 0 or st.st_size > max_file_bytes:
                            continue
                        raw_txt = p.read_text(encoding="utf-8", errors="ignore")
                    except OSError:
                        continue
                    if not raw_txt.strip():
                        continue
                    files_indexed += 1
                    bytes_indexed += st.st_size
                    rel = str(p.relative_to(src)).replace("\\", "/")
                    repo_label = src.name
                    # Split into bounded chunks preserving line boundaries
                    lines = raw_txt.splitlines()
                    buf: list[str] = []
                    buf_len = 0
                    start_line = 1
                    for ln_no, line in enumerate(lines, 1):
                        buf.append(line)
                        buf_len += len(line) + 1
                        if buf_len >= chunk_chars or ln_no == len(lines):
                            body = _scrub_text("\n".join(buf), chunk_chars + 200).strip()
                            if len(body) >= 24:
                                chunks.append({
                                    "item_id": f"{repo_label}/{rel}:L{start_line}-L{ln_no}",
                                    "domain": slug,
                                    "path": f"{repo_label}/{rel}",
                                    "start_line": start_line,
                                    "end_line": ln_no,
                                    "text": body,
                                    "source": slug,
                                })
                            buf = []
                            buf_len = 0
                            start_line = ln_no + 1
                if files_indexed >= max_files:
                    break

        # 1. Write contiguous VSA mmap slab inside cartridge
        slab_store = NeocortexMmapSlabStore(cart_dir / "vsa")
        # Clear old slabs on full cartridge rebuild so cartridge stays immutable & compact
        if (cart_dir / "vsa").exists():
            shutil.rmtree(cart_dir / "vsa", ignore_errors=True)
        slab_res = slab_store.write_slab(chunks, slab_tag=slug)

        # 2. Build read-only SQLite FTS5 index
        fts_path = cart_dir / f"{slug}.fts.sqlite"
        tmp_fts = cart_dir / f".{slug}.fts.sqlite.tmp"
        if tmp_fts.exists():
            tmp_fts.unlink()
        conn = sqlite3.connect(str(tmp_fts))
        try:
            conn.execute("PRAGMA journal_mode=OFF")
            conn.execute("PRAGMA synchronous=OFF")
            conn.execute("PRAGMA cache_size=-512")
            conn.execute("PRAGMA temp_store=FILE")
            conn.execute(
                "CREATE VIRTUAL TABLE chunks_fts USING fts5(item_id UNINDEXED, path, start_line UNINDEXED, end_line UNINDEXED, text, tokenize='unicode61')"
            )
            conn.executemany(
                "INSERT INTO chunks_fts(item_id, path, start_line, end_line, text) VALUES (?, ?, ?, ?, ?)",
                [(c["item_id"], c["path"], c["start_line"], c["end_line"], c["text"]) for c in chunks],
            )
            conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('optimize')")
            conn.commit()
        finally:
            conn.close()
        os.replace(tmp_fts, fts_path)

        sqfs_bytes = 0
        sqfs_path = cart_dir / f"{slug}.sqfs"
        if build_squashfs and shutil.which("mksquashfs"):
            valid_dirs = [str(Path(d)) for d in source_dirs if Path(d).exists()]
            if valid_dirs:
                tmp_sq = cart_dir / f".{slug}.sqfs.tmp"
                if tmp_sq.exists():
                    tmp_sq.unlink()
                try:
                    subprocess.run(
                        [shutil.which("mksquashfs"), *valid_dirs, str(tmp_sq), "-comp", "zstd", "-noappend", "-quiet"],
                        timeout=120,
                        check=True,
                    )
                    os.replace(tmp_sq, sqfs_path)
                    sqfs_bytes = sqfs_path.stat().st_size
                except Exception:
                    if tmp_sq.exists():
                        tmp_sq.unlink()

        manifest = {
            "version": 1,
            "cartridge": slug,
            "built_at": _utc_now(),
            "source_dirs": [str(d) for d in source_dirs],
            "files_indexed": files_indexed,
            "bytes_indexed": bytes_indexed,
            "chunk_count": len(chunks),
            "vsa_bytes": int(slab_res.get("slab_bytes", 0)),
            "fts_bytes": fts_path.stat().st_size if fts_path.exists() else 0,
            "sqfs_bytes": sqfs_bytes,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        _atomic_write_bytes(cart_dir / "manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))
        del chunks
        _release_heap_memory()
        return {"ok": True, **manifest}

    def query(self, query: str, *, cartridge: str | None = None, top_k: int = 6) -> dict[str, Any]:
        """Hybrid FTS5 BM25 + mmap VSA recall across mounted Knowledge Cartridges."""
        t0 = time.perf_counter()
        if not self.root.exists():
            return {"ok": True, "hits": [], "cartridges_searched": 0, "elapsed_ms": 0.0}
        k = max(1, min(32, int(top_k)))
        target_dirs = (
            [self.root / _safe_slug(cartridge)]
            if cartridge
            else sorted(p for p in self.root.iterdir() if p.is_dir() and (p / "manifest.json").exists())
        )
        merged: dict[str, dict[str, Any]] = {}
        searched = 0
        fts_tokens = re.findall(r"[A-Za-z0-9_]{2,}", query)[:8]
        fts_expr = " OR ".join(f'"{t}"' for t in fts_tokens) if fts_tokens else ""

        for cdir in target_dirs:
            if not cdir.is_dir():
                continue
            slug = cdir.name
            searched += 1
            # 1. Exact FTS5 BM25 recall
            fts_path = cdir / f"{slug}.fts.sqlite"
            if fts_expr and fts_path.exists():
                try:
                    conn = sqlite3.connect(f"file:{fts_path}?mode=ro&immutable=1", uri=True)
                    try:
                        conn.execute("PRAGMA cache_size=-512")
                        rows = conn.execute(
                            "SELECT item_id, path, start_line, end_line, substr(text, 1, 600), bm25(chunks_fts) AS rank "
                            "FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?",
                            (fts_expr, k * 2),
                        ).fetchall()
                        for item_id, fpath, sl, el, snippet, bm in rows:
                            score = round(1.0 / (1.0 + max(0.0, abs(float(bm)))), 4) + 0.35
                            merged[item_id] = {
                                "cartridge": slug,
                                "item_id": item_id,
                                "path": fpath,
                                "start_line": sl,
                                "end_line": el,
                                "snippet": snippet,
                                "score": round(score, 4),
                                "mode": "fts5",
                            }
                    finally:
                        conn.close()
                except sqlite3.Error:
                    pass

            # 2. Semantic mmap VSA recall
            vsa_dir = cdir / "vsa"
            if vsa_dir.exists():
                vsa_res = NeocortexMmapSlabStore(vsa_dir).recall(query, top_k=k, min_similarity=0.515)
                for h in vsa_res.get("hits", []):
                    iid = str(h.get("item_id") or "")
                    sim = float(h.get("similarity") or 0.0)
                    if iid in merged:
                        merged[iid]["score"] = round(merged[iid]["score"] + sim * 0.5, 4)
                        merged[iid]["mode"] = "hybrid_fts5_vsa"
                    else:
                        merged[iid] = {
                            "cartridge": slug,
                            "item_id": iid,
                            "snippet": str(h.get("text") or "")[:600],
                            "score": round(sim, 4),
                            "mode": "vsa_mmap",
                        }

        ranked = sorted(merged.values(), key=lambda x: x["score"], reverse=True)[:k]
        return {
            "ok": True,
            "hits": ranked,
            "cartridges_searched": searched,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def list_cartridges(self) -> list[dict[str, Any]]:
        if not self.root.exists():
            return []
        out: list[dict[str, Any]] = []
        for p in sorted(self.root.iterdir()):
            mf = p / "manifest.json"
            if mf.exists():
                try:
                    out.append(json.loads(mf.read_text(encoding="utf-8")))
                except Exception:
                    pass
        return out


# ---------------------------------------------------------------------------
# Organ 4 — Darwin Gene Bank & Negative VSA Repeller Museum
# ---------------------------------------------------------------------------

class DarwinGeneBank:
    """Immutable genome fossil archive + Negative VSA Repellers preventing repeat regressions."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._lock = threading.Lock()
        self._repellers = NeocortexMmapSlabStore(self.root / "repellers")

    @property
    def ledger_path(self) -> Path:
        return self.root / "genomes.jsonl"

    def record_fossil(
        self,
        *,
        genome_id: str,
        genome: dict[str, Any],
        fitness: float,
        outcome: str = "promoted",
        summary: str = "",
        metrics: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.root.mkdir(parents=True, exist_ok=True)
        rec = {
            "genome_id": _safe_slug(genome_id, f"g_{int(time.time())}"),
            "ts": _utc_now(),
            "outcome": str(outcome or "promoted").lower(),
            "fitness": round(float(fitness), 5),
            "summary": _scrub_text(summary, 500),
            "metrics": metrics or {},
            "genome": genome,
            "blake2s": _blake2s_hex(json.dumps(genome, sort_keys=True).encode("utf-8"))[:20],
        }
        with self._lock:
            with open(self.ledger_path, "ab") as f:
                f.write((json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())

        repeller_written = 0
        if rec["outcome"] in ("failed", "reverted", "rejected", "regression"):
            rep_text = f"{rec['summary']} {json.dumps(genome, sort_keys=True)[:900]}"
            rep_res = self._repellers.write_slab(
                [{"item_id": f"rep:{rec['genome_id']}", "domain": "repeller", "text": rep_text, "reward": -1.0}],
                slab_tag="repeller",
            )
            repeller_written = int(rep_res.get("written", 0))
        return {"ok": True, "genome_id": rec["genome_id"], "outcome": rec["outcome"], "repeller_written": repeller_written}

    def check_repeller(self, candidate_description: str, *, threshold: float = 0.60) -> dict[str, Any]:
        res = self._repellers.recall(candidate_description, top_k=3, domain="repeller", min_similarity=threshold)
        hits = res.get("hits", [])
        return {
            "ok": True,
            "repelled": len(hits) > 0,
            "top_similarity": hits[0]["similarity"] if hits else 0.0,
            "matches": hits,
            "elapsed_ms": res.get("elapsed_ms", 0.0),
        }

    def best_ancestor(self) -> dict[str, Any]:
        if not self.ledger_path.exists():
            return {"ok": True, "best": None, "total_fossils": 0}
        best = None
        total = 0
        for line in self.ledger_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
                total += 1
                if rec.get("outcome") in ("promoted", "baseline", "healthy"):
                    if best is None or float(rec.get("fitness", -999)) > float(best.get("fitness", -999)):
                        best = rec
            except Exception:
                continue
        return {"ok": True, "best": best, "total_fossils": total}

    def status(self) -> dict[str, Any]:
        anc = self.best_ancestor()
        rep = self._repellers.status()
        return {
            "root": str(self.root),
            "total_fossils": anc["total_fossils"],
            "best_genome_id": anc["best"]["genome_id"] if anc["best"] else None,
            "best_fitness": anc["best"]["fitness"] if anc["best"] else None,
            "repeller_count": rep["total_engrams"],
        }


# ---------------------------------------------------------------------------
# Organ 5 — Merkle Flight-Recorder Black-Box (Append-Only Zstd/Zlib Chain)
# ---------------------------------------------------------------------------

class MerkleBlackBoxRecorder:
    """Tamper-evident BLAKE2s Merkle-chained batched flight recorder across the 3-node mesh."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._lock = threading.Lock()

    @property
    def chain_path(self) -> Path:
        return self.root / "chain.jsonl"

    def _read_chain(self) -> list[dict[str, Any]]:
        if not self.chain_path.exists():
            return []
        rows: list[dict[str, Any]] = []
        for line in self.chain_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
        return rows

    @staticmethod
    def _merkle_root(leaves: list[bytes]) -> str:
        if not leaves:
            return _blake2s_hex(b"EMPTY_MERKLE")
        layer = [hashlib.blake2s(x, digest_size=32).digest() for x in leaves]
        while len(layer) > 1:
            nxt: list[bytes] = []
            for i in range(0, len(layer), 2):
                left = layer[i]
                right = layer[i + 1] if i + 1 < len(layer) else left
                nxt.append(hashlib.blake2s(left + right, digest_size=32).digest())
            layer = nxt
        return layer[0].hex()

    def append_block(self, events: list[dict[str, Any]], *, node: str = "") -> dict[str, Any]:
        t0 = time.perf_counter()
        self.root.mkdir(parents=True, exist_ok=True)
        clean_lines: list[bytes] = []
        nodes: set[str] = set()
        if node:
            nodes.add(node)
        for ev in events:
            if not isinstance(ev, dict):
                continue
            scrubbed = json.loads(_scrub_text(json.dumps(ev, ensure_ascii=False), 8192))
            if scrubbed.get("node"):
                nodes.add(str(scrubbed["node"]))
            clean_lines.append((json.dumps(scrubbed, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
        if not clean_lines:
            return {"ok": True, "written": 0}

        with self._lock:
            chain = self._read_chain()
            seq = len(chain) + 1
            prev_hash = chain[-1]["block_hash"] if chain else "0" * 64
            raw_bytes = b"".join(clean_lines)
            codec, comp_bytes = _compress_payload(raw_bytes)
            ext = "zst" if codec == "zstd" else "zlib"
            fname = f"blk_{seq:06d}.jsonl.{ext}"
            _atomic_write_bytes(self.root / fname, comp_bytes)

            m_root = self._merkle_root(clean_lines)
            payload_hash = _blake2s_hex(comp_bytes)
            block_hash = _blake2s_hex(f"{seq}|{prev_hash}|{m_root}|{payload_hash}".encode("utf-8"))
            header = {
                "seq": seq,
                "ts": _utc_now(),
                "file": fname,
                "codec": codec,
                "event_count": len(clean_lines),
                "raw_bytes": len(raw_bytes),
                "compressed_bytes": len(comp_bytes),
                "ratio": round(len(raw_bytes) / max(1, len(comp_bytes)), 2),
                "nodes": sorted(nodes) or [platform.node()],
                "prev_hash": prev_hash,
                "merkle_root": m_root,
                "payload_hash": payload_hash,
                "block_hash": block_hash,
            }
            with open(self.chain_path, "ab") as f:
                f.write((json.dumps(header, separators=(",", ":")) + "\n").encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
            return {"ok": True, **header, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)}

    def verify_chain(self) -> dict[str, Any]:
        chain = self._read_chain()
        prev = "0" * 64
        tampered: list[int] = []
        total_events = 0
        for rec in chain:
            seq = int(rec.get("seq", 0))
            total_events += int(rec.get("event_count", 0))
            fpath = self.root / str(rec.get("file") or "")
            if rec.get("prev_hash") != prev or not fpath.exists():
                tampered.append(seq)
                prev = str(rec.get("block_hash") or "")
                continue
            comp = fpath.read_bytes()
            p_hash = _blake2s_hex(comp)
            expected = _blake2s_hex(f"{seq}|{prev}|{rec.get('merkle_root')}|{p_hash}".encode("utf-8"))
            if p_hash != rec.get("payload_hash") or expected != rec.get("block_hash"):
                tampered.append(seq)
            prev = str(rec.get("block_hash") or "")
        return {
            "ok": len(tampered) == 0,
            "verified": len(tampered) == 0,
            "blocks": len(chain),
            "total_events": total_events,
            "tampered_blocks": tampered,
            "head_hash": chain[-1]["block_hash"][:16] if chain else None,
        }

    def status(self) -> dict[str, Any]:
        chain = self._read_chain()
        raw_total = sum(int(r.get("raw_bytes", 0)) for r in chain)
        comp_total = sum(int(r.get("compressed_bytes", 0)) for r in chain)
        return {
            "root": str(self.root),
            "blocks": len(chain),
            "total_events": sum(int(r.get("event_count", 0)) for r in chain),
            "raw_kb": round(raw_total / 1024.0, 1),
            "compressed_kb": round(comp_total / 1024.0, 1),
            "compression_ratio": round(raw_total / max(1, comp_total), 2) if comp_total else 0.0,
            "head_hash": chain[-1]["block_hash"][:16] if chain else None,
        }


# ---------------------------------------------------------------------------
# Organ 6 — Physical HoloBackup Shard #3 (GF(256) K=2,N=3) + Spore Kit
# ---------------------------------------------------------------------------

class HoloShardAndSporeEngine:
    """Writes GF(256) (K=2,N=3) physical cold shards (3-node distributed) + Portable Living Spore."""

    def __init__(
        self,
        holo_root: Path,
        spore_root: Path,
        ssd_shard_root: Path | None = None,
        remote_shard_root: Path | None = None,
    ) -> None:
        self.holo_root = Path(holo_root)
        self.spore_root = Path(spore_root)
        self.ssd_shard_root = Path(ssd_shard_root or (Path.home() / ".local" / "share" / "chimera" / "holo-shards"))
        self.remote_shard_root = Path(
            remote_shard_root or (Path.home() / ".local" / "share" / "chimera" / "holo-remote-shards")
        )

    def receive_remote_shard(
        self,
        *,
        snap_id: str,
        shard_idx: int,
        shard_b64: str,
        expected_blake2s: str = "",
        origin_node: str = "",
    ) -> dict[str, Any]:
        """Store an incoming GF(256) peer shard (e.g. Shard #2 from svhome onto Win #1 / Win #3)."""
        sid = _safe_slug(snap_id)
        idx = int(shard_idx)
        if idx not in (1, 2, 3):
            return {"ok": False, "error": "invalid_shard_idx"}
        try:
            raw = base64.b64decode(shard_b64.encode("ascii"), validate=True)
        except Exception:
            return {"ok": False, "error": "invalid_base64_shard"}
        got_h = _blake2s_hex(raw)[:20]
        if expected_blake2s and got_h != expected_blake2s[:20]:
            return {"ok": False, "error": "shard_blake2s_mismatch", "expected": expected_blake2s[:20], "got": got_h}
        self.remote_shard_root.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(self.remote_shard_root / f"{sid}.shard{idx}.bin", raw, mode=0o600)
        meta = {
            "snap_id": sid,
            "shard_idx": idx,
            "bytes": len(raw),
            "blake2s": got_h,
            "origin_node": _safe_slug(origin_node, "peer"),
            "received_at": _utc_now(),
        }
        _atomic_write_bytes(self.remote_shard_root / f"{sid}.shard{idx}.meta.json", json.dumps(meta, indent=2).encode("utf-8"))
        return {"ok": True, **meta}

    def fetch_remote_shard(self, snap_id: str, shard_idx: int = 2) -> dict[str, Any]:
        sid = _safe_slug(snap_id)
        p = self.remote_shard_root / f"{sid}.shard{int(shard_idx)}.bin"
        if not p.is_file():
            return {"ok": False, "error": f"remote_shard_not_found:{sid}.shard{shard_idx}"}
        raw = p.read_bytes()
        return {
            "ok": True,
            "snap_id": sid,
            "shard_idx": int(shard_idx),
            "bytes": len(raw),
            "blake2s": _blake2s_hex(raw)[:20],
            "shard_b64": base64.b64encode(raw).decode("ascii"),
        }

    def create_gf256_snapshot(
        self,
        label: str,
        files: list[Path],
        *,
        distribute_to_peers: bool = False,
    ) -> dict[str, Any]:
        """Bundle critical configs/systemd/state into 3 GF(256) information-theoretic shards.

        True 3-Node Fault Tolerance:
          - Shard #1 stays on local SSD (svhome)
          - Shard #2 pushes to remote peers (Win #1 & Win #3); local SSD Shard #2 is zeroed & shredded once remote receipt is confirmed!
          - Shard #3 lands physically on Kioxia USB (1 shard leaks 0.000 bits!)
        """
        t0 = time.perf_counter()
        self.holo_root.mkdir(parents=True, exist_ok=True)
        self.ssd_shard_root.mkdir(parents=True, exist_ok=True)
        entries: list[dict[str, Any]] = []
        raw_parts = bytearray()
        for p in files:
            p = Path(p)
            if not p.is_file():
                continue
            try:
                data = p.read_bytes()
            except OSError:
                continue
            if len(data) > 16 * 1024 * 1024:
                continue
            entries.append({"path": str(p), "size": len(data), "blake2s": _blake2s_hex(data)[:24]})
            raw_parts.extend(struct.pack("<I", len(str(p).encode("utf-8"))))
            raw_parts.extend(str(p).encode("utf-8"))
            raw_parts.extend(struct.pack("<I", len(data)))
            raw_parts.extend(data)

        if not entries:
            return {"ok": False, "error": "no_files_to_shard"}

        codec, comp = _compress_payload(bytes(raw_parts))
        comp_blake2s = _blake2s_hex(comp)
        # GF(256) (K=2, N=3) with coeffs (1,1), (1,2), (1,3) — any 2 of 3 recover exact plaintext; 1 leaks 0 bits!
        shards = split_secret_gf256_2of3(comp)
        s1 = shards[0][2]
        s2 = shards[1][2]
        s3 = shards[2][2]
        # Cryptographic self-check: recover exact compressed payload from Shard #1 (SSD) + Shard #3 (USB)
        recovered = reconstruct_secret_gf256_2of3(shards[0], shards[2])
        verified_k2_n3 = recovered == comp

        snap_id = f"{_safe_slug(label)}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
        s1_h = _blake2s_hex(s1)[:20]
        s2_h = _blake2s_hex(s2)[:20]
        s3_h = _blake2s_hex(s3)[:20]
        _atomic_write_bytes(self.ssd_shard_root / f"{snap_id}.shard1.bin", s1, mode=0o600)
        s2_local_path = self.ssd_shard_root / f"{snap_id}.shard2.bin"
        _atomic_write_bytes(s2_local_path, s2, mode=0o600)
        _atomic_write_bytes(self.holo_root / f"{snap_id}.shard3.bin", s3, mode=0o600)

        distributed_nodes: list[str] = []
        local_shard2_shredded = False
        if distribute_to_peers:
            peers, hdrs = _mesh_peers_and_headers()
            s2_b64 = base64.b64encode(s2).decode("ascii")
            for pr in peers:
                ok_p, resp_p, _ = _peer_call_json(
                    pr["endpoints"],
                    "POST",
                    "/v1/organ/holo/receive-shard",
                    payload={
                        "snap_id": snap_id,
                        "shard_idx": 2,
                        "shard_b64": s2_b64,
                        "expected_blake2s": s2_h,
                        "origin_node": platform.node(),
                    },
                    headers=hdrs,
                    timeout_s=3.0,
                )
                if ok_p and resp_p.get("ok") and resp_p.get("blake2s") == s2_h:
                    distributed_nodes.append(pr["name"])
            if distributed_nodes:
                # Eliminate collocation: svhome SSD now holds ONLY Shard #1 (0 bits leaked!)
                local_shard2_shredded = _secure_unlink(s2_local_path)

        meta = {
            "version": 2,
            "scheme": "GF256_K2_N3_IT_SECRET",
            "snap_id": snap_id,
            "created_at": _utc_now(),
            "codec": codec,
            "file_count": len(entries),
            "raw_bytes": len(raw_parts),
            "compressed_bytes": len(comp),
            "compressed_blake2s": comp_blake2s[:24],
            "shard_bytes": len(s3),
            "verified_k2_n3": verified_k2_n3,
            "shard1_blake2s": s1_h,
            "shard2_blake2s": s2_h,
            "shard3_blake2s": s3_h,
            "distributed_shard2_nodes": distributed_nodes,
            "local_shard2_shredded": local_shard2_shredded,
            "files": entries[:64],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        _atomic_write_bytes(self.holo_root / f"{snap_id}.meta.json", json.dumps(meta, indent=2).encode("utf-8"))
        return {"ok": verified_k2_n3, **meta}

    def verify_gf256_snapshot(self, snap_id: str | None = None, *, verify_remote_pair: bool = True) -> dict[str, Any]:
        """Verify K=2,N=3 reconstruction for (SSD Shard #1 + USB Shard #3) AND (Remote Peer Shard #2 + USB Shard #3)."""
        metas = sorted(self.holo_root.glob("*.meta.json")) if self.holo_root.exists() else []
        if not metas:
            return {"ok": False, "error": "no_holo_snapshots"}
        meta_path = (self.holo_root / f"{_safe_slug(snap_id)}.meta.json") if snap_id else metas[-1]
        if not meta_path.exists():
            return {"ok": False, "error": f"snapshot_not_found:{meta_path.name}"}
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        sid = str(meta["snap_id"])
        s1_p = self.ssd_shard_root / f"{sid}.shard1.bin"
        s3_p = self.holo_root / f"{sid}.shard3.bin"
        if not (s1_p.exists() and s3_p.exists()):
            return {"ok": False, "error": "missing_shard_pair", "snap_id": sid}
        s1 = s1_p.read_bytes()
        s3 = s3_p.read_bytes()
        recovered = reconstruct_secret_gf256_2of3((0, SHARD_COEFFS[0], s1), (2, SHARD_COEFFS[2], s3))
        got_h = _blake2s_hex(recovered)[:24]
        expected_h = str(meta.get("compressed_blake2s") or "")
        match = (got_h == expected_h) and (len(recovered) == int(meta.get("compressed_bytes") or len(recovered)))

        remote_pair_verified = False
        remote_pair_node = None
        if verify_remote_pair and meta.get("distributed_shard2_nodes"):
            peers, hdrs = _mesh_peers_and_headers()
            target_names = set(meta.get("distributed_shard2_nodes") or [])
            for pr in peers:
                if pr["name"] not in target_names:
                    continue
                ok_f, r_data, _ = _peer_call_json(
                    pr["endpoints"],
                    "GET",
                    f"/v1/organ/holo/remote-shard?snap_id={urllib.parse.quote(sid)}&shard_idx=2",
                    headers=hdrs,
                    timeout_s=2.5,
                )
                if ok_f and r_data.get("ok") and r_data.get("shard_b64"):
                    s2_rem = base64.b64decode(r_data["shard_b64"].encode("ascii"))
                    rec2 = reconstruct_secret_gf256_2of3((1, SHARD_COEFFS[1], s2_rem), (2, SHARD_COEFFS[2], s3))
                    if _blake2s_hex(rec2)[:24] == expected_h and len(rec2) == len(recovered):
                        remote_pair_verified = True
                        remote_pair_node = pr["name"]
                        break

        return {
            "ok": match,
            "verified": match,
            "snap_id": sid,
            "shard_pair": "ssd_shard1+usb_shard3",
            "reconstructed_bytes": len(recovered),
            "blake2s_prefix": got_h,
            "distributed_shard2_nodes": meta.get("distributed_shard2_nodes") or [],
            "local_shard2_shredded": bool(meta.get("local_shard2_shredded", False)),
            "remote_pair_verified": remote_pair_verified,
            "remote_pair_node": remote_pair_node,
        }

    def export_portable_spore(
        self,
        *,
        chimera_repo: Path,
        neocortex_dir: Path,
        gene_bank_dir: Path,
    ) -> dict[str, Any]:
        """Package a portable self-germinating CHIMERA Spore onto USB."""
        t0 = time.perf_counter()
        self.spore_root.mkdir(parents=True, exist_ok=True)
        # Write germinate.py bootstrapper that boots a portable CHIMERA runtime straight from USB
        germinate_py = '''#!/usr/bin/env python3
"""CHIMERA Portable Living Spore Germinator — boots CHIMERA Neocortex + Antibodies from USB in <3s."""
import json, pathlib, sys
spore_dir = pathlib.Path(__file__).resolve().parent
organ_root = spore_dir.parent
manifest = json.loads((spore_dir / "spore_manifest.json").read_text(encoding="utf-8"))
print(f"[CHIMERA-SPORE] Germinating spore {manifest['spore_id']} from {organ_root}")
print(f"  Neocortex slabs : {manifest.get('neocortex_engrams', 0)} engrams")
print(f"  Gene fossils    : {manifest.get('gene_fossils', 0)} genomes")
print(f"  Cartridges      : {', '.join(manifest.get('cartridges', [])) or 'none'}")
print("  Run: CHIMERA_ORGAN_ROOT=" + str(organ_root) + " python3 -m chimera_tp daemon")
'''
        _atomic_write_bytes(self.spore_root / "germinate.py", germinate_py.encode("utf-8"), mode=0o755)

        neo_st = NeocortexMmapSlabStore(neocortex_dir).status()
        gb_st = DarwinGeneBank(gene_bank_dir).status()
        carts = [c.get("cartridge") for c in KnowledgeCartridgeRack(self.spore_root.parent / "cartridges").list_cartridges()]

        # Create or preserve portable git bundle of chimera-tp (+ tquota if staged)
        bpath = self.spore_root / "chimera-tp.bundle"
        bundle_bytes = bpath.stat().st_size if bpath.is_file() else 0
        if (chimera_repo / ".git").exists() and shutil.which("git"):
            try:
                subprocess.run(
                    ["git", "-C", str(chimera_repo), "bundle", "create", str(bpath), "HEAD"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                    check=True,
                )
                bundle_bytes = bpath.stat().st_size
            except Exception:
                pass
        tq_bundle = self.spore_root / "tquota-relay.bundle"
        tq_bundle_bytes = tq_bundle.stat().st_size if tq_bundle.is_file() else 0

        manifest = {
            "version": 2,
            "spore_id": f"spore_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}",
            "host_origin": platform.node(),
            "created_at": _utc_now(),
            "neocortex_engrams": neo_st["total_engrams"],
            "neocortex_slabs": neo_st["slab_count"],
            "gene_fossils": gb_st["total_fossils"],
            "cartridges": carts,
            "chimera_bundle_bytes": bundle_bytes,
            "tquota_bundle_bytes": tq_bundle_bytes,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        _atomic_write_bytes(self.spore_root / "spore_manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))
        return {"ok": True, **manifest}

    def status(self) -> dict[str, Any]:
        shards = sorted(self.holo_root.glob("*.shard3.bin")) if self.holo_root.exists() else []
        spore_mf = self.spore_root / "spore_manifest.json"
        spore_info = None
        if spore_mf.exists():
            try:
                spore_info = json.loads(spore_mf.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {
            "holo_shard3_count": len(shards),
            "holo_total_kb": round(sum(p.stat().st_size for p in shards) / 1024.0, 1),
            "latest_shard3": shards[-1].name if shards else None,
            "spore_ready": spore_info is not None,
            "latest_spore_id": spore_info.get("spore_id") if spore_info else None,
        }


# ---------------------------------------------------------------------------
# Pre-Edit Pain-Reflex Guard (Constitutional Invariants + VSA Repeller Veto)
# ---------------------------------------------------------------------------

_PAIN_CONSTITUTIONAL_RULES: tuple[tuple[str, str, re.Pattern[str], str], ...] = (
    (
        "effort_downgrade_veto",
        "constitutional_veto",
        re.compile(
            r"""(?:["']effortMutationAllowed["']\s*:\s*true|"""
            r"""effortMutationAllowed\s*=\s*(?:True|true)|"""
            r"""["']reasoning_effort["']\s*:\s*["'](?:low|minimal)["'])""",
            re.IGNORECASE,
        ),
        "Forbidden invariant breach: downgrading xhigh/max reasoning effort or enabling effortMutationAllowed.",
    ),
    (
        "gemini_prefix_mutation_veto",
        "constitutional_veto",
        re.compile(
            r"""(?:rewriteSystemInstruction\s*=\s*true|mutatePrefixCache\s*=\s*true)""",
            re.IGNORECASE,
        ),
        "Forbidden invariant breach: mutating immutable systemInstruction / cached prompt prefix.",
    ),
    (
        "windows_start_process_daemon",
        "advisory",
        re.compile(r"""Start-Process\b[^\n]{0,120}(?:python|node|chimera_tp|server\.js)""", re.IGNORECASE),
        "Advisory: Windows background daemons should use WMI Win32_Process.Create rather than Start-Process.",
    ),
    (
        "svhome_tmp_edquot_hazard",
        "advisory",
        re.compile(r"""(?:rsync|tar)\b[^\n]{0,120}\s/tmp/[A-Za-z0-9_.-]+""", re.IGNORECASE),
        "Advisory: svhome /tmp has strict EDQUOT quota; stage archives under /home/svhome/ instead.",
    ),
)


class PainReflexGuard:
    """Combines sub-millisecond constitutional regex vetoes with 10k-bit VSA Negative Repellers."""

    def __init__(self, gene_bank: DarwinGeneBank) -> None:
        self.gene_bank = gene_bank

    def check(
        self,
        candidate_text: str,
        *,
        rel_paths: list[str] | None = None,
        vsa_threshold: float = 0.66,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        paths = [str(p).replace("\\", "/") for p in (rel_paths or [])]
        # Skip self-referential test files and organ rule definitions to avoid false positives
        if paths and all(
            p.startswith("tests/") or "/tests/" in p or p.endswith("kioxia_organ.py")
            for p in paths
        ):
            return {
                "ok": True,
                "triggered": False,
                "veto": False,
                "severity": "none",
                "skipped_reason": "test_or_self_definition",
                "rule_hits": [],
                "repeller_hits": [],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        rule_hits: list[dict[str, str]] = []
        severity = "none"
        veto = False
        # Immutable GEMINI.md edit guard
        for p in paths:
            if Path(p).name.upper() == "GEMINI.MD":
                rule_hits.append({
                    "rule": "immutable_gemini_md_veto",
                    "severity": "constitutional_veto",
                    "detail": "GEMINI.md is strictly immutable; never edit it.",
                })
                veto = True
                severity = "constitutional_veto"

        text = str(candidate_text or "")
        for name, sev, rx, msg in _PAIN_CONSTITUTIONAL_RULES:
            if rx.search(text):
                rule_hits.append({"rule": name, "severity": sev, "detail": msg})
                if sev == "constitutional_veto":
                    veto = True
                    severity = "constitutional_veto"
                elif severity == "none":
                    severity = "advisory"

        rep_hits: list[dict[str, Any]] = []
        if len(text.strip()) >= 20:
            rep = self.gene_bank.check_repeller(text[:1600], threshold=vsa_threshold)
            if rep.get("repelled"):
                rep_hits = list(rep.get("matches") or [])
                if severity == "none":
                    severity = "advisory"

        triggered = bool(rule_hits or rep_hits)
        return {
            "ok": True,
            "triggered": triggered,
            "veto": veto,
            "severity": severity,
            "rule_hits": rule_hits,
            "repeller_hits": rep_hits[:3],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }


# ---------------------------------------------------------------------------
# Unified Facade — KioxiaPhysicalOrgan (S-Tier Trinity Hive Mind)
# ---------------------------------------------------------------------------

class KioxiaPhysicalOrgan:
    """Unified controller for all 6 CHIMERA biological organs + 3-Node Trinity Hive Mind."""

    def __init__(
        self,
        organ_root: Path | str = DEFAULT_ORGAN_ROOT,
        ssd_share_path: Path | str = DEFAULT_SSD_SHARE_PATH,
        require_usb_block: bool = True,
        remote_proxy_enabled: bool | None = None,
    ) -> None:
        self.root = Path(organ_root)
        self.remote_proxy_enabled = (
            bool(remote_proxy_enabled)
            if remote_proxy_enabled is not None
            else (Path(organ_root) == DEFAULT_ORGAN_ROOT)
        )
        self.sovereign = SovereignPresenceSensor(
            self.root, Path(ssd_share_path), require_usb_block=require_usb_block
        )
        self.neocortex = NeocortexMmapSlabStore(self.root / "neocortex")
        self.cartridges = KnowledgeCartridgeRack(self.root / "cartridges")
        self.gene_bank = DarwinGeneBank(self.root / "gene-bank")
        self.pain_guard = PainReflexGuard(self.gene_bank)
        self.blackbox = MerkleBlackBoxRecorder(self.root / "blackbox")
        self.holo = HoloShardAndSporeEngine(self.root / "holo-shard3", self.root / "spore-kit")
        # Attempt non-destructive sovereign presence check on init
        if self.root.exists() and self.sovereign.usb_share_path.exists():
            try:
                self.sovereign.unlock(reason="daemon_boot")
            except Exception:
                pass

    def is_local_mounted(self) -> bool:
        return self.root.exists() and (
            (self.root / "neocortex").exists() or self.sovereign.usb_share_path.exists()
        )

    def _proxy_to_organ_hub(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout_s: float = 1.5,
    ) -> dict[str, Any] | None:
        """Transparently route organ queries from Win #1 / Win #3 to svhome's Kioxia Organ hub."""
        if not self.remote_proxy_enabled or self.is_local_mounted():
            return None
        peers, hdrs = _mesh_peers_and_headers(role_filter="hub")
        if not peers:
            peers, hdrs = _mesh_peers_and_headers()
        for pr in peers:
            ok_p, data, rtt = _peer_call_json(
                pr["endpoints"], method, path, payload=payload, headers=hdrs, timeout_s=timeout_s
            )
            if ok_p and isinstance(data, dict):
                data["routed_via_organ_hub"] = pr["name"]
                data["remote_rtt_ms"] = rtt
                return data
        return None

    def local_node_fingerprint(self) -> dict[str, Any]:
        """Return SHA-256 of core CHIMERA/TQuota files + live RSS + TQuota probe (zero PII/IPs)."""
        core = _discover_local_core_files()
        hashes: dict[str, str] = {}
        for rel, fp in sorted(core.items()):
            try:
                hashes[rel] = hashlib.sha256(fp.read_bytes()).hexdigest()
            except OSError:
                pass
        tquota_ok = False
        try:
            with urllib.request.urlopen("http://127.0.0.1:12504/api/health", timeout=1.5) as r:
                tquota_ok = r.status == 200
        except Exception:
            try:
                with urllib.request.urlopen("http://127.0.0.1:12504/api/darwin/invariant-gate", timeout=1.5) as r:
                    tquota_ok = r.status == 200
            except Exception:
                tquota_ok = False
        rss = _local_rss_mib()
        return {
            "ok": True,
            "node_name": platform.node(),
            "os": platform.system(),
            "pid": os.getpid(),
            "rss_mib": rss,
            "law2_rss_ok": (rss == 0.0) or (rss < 80.0),
            "tquota_ok": tquota_ok,
            "organ_local_mounted": self.is_local_mounted(),
            "sovereign_state": self.sovereign.status().get("state"),
            "core_hashes": hashes,
            "ts": _utc_now(),
        }

    def local_harvest_payload(self, *, max_items: int = 64) -> dict[str, Any]:
        """Expose sanitized local blackboard + VSA memory summaries for nocturnal 3-node harvest."""
        items: list[dict[str, Any]] = []
        home = Path.home()
        node = platform.node()
        bb_path = home / ".chimera" / "trinity_blackboard.json"
        if bb_path.is_file():
            try:
                data = json.loads(bb_path.read_text(encoding="utf-8", errors="ignore"))
                entries = data.get("entries") if isinstance(data, dict) else (data if isinstance(data, list) else [])
                for e in (entries or [])[-max_items:]:
                    if not isinstance(e, dict):
                        continue
                    summ = _scrub_text(str(e.get("summary") or ""), 1200)
                    if len(summ) < 16:
                        continue
                    items.append({
                        "item_id": f"bb:{_safe_slug(node)}:{e.get('entry_id') or e.get('seq')}",
                        "domain": _safe_slug(str(e.get("topic") or "blackboard")),
                        "text": summ,
                        "source": f"peer_blackboard:{node}",
                        "ts": str(e.get("created_at") or _utc_now()),
                    })
            except Exception:
                pass
        return {"ok": True, "node_name": node, "count": len(items), "items": items[:max_items]}

    def harvest_from_peers(self) -> dict[str, Any]:
        """Pull sanitized engrams from Win #1 & Win #3 over Mycelium and fuse into Kioxia Neocortex."""
        t0 = time.perf_counter()
        peers, hdrs = _mesh_peers_and_headers()
        pulled: list[dict[str, Any]] = []
        peer_stats: dict[str, Any] = {}
        for pr in peers:
            ok_p, data, rtt = _peer_call_json(
                pr["endpoints"], "GET", "/v1/organ/local-harvest", headers=hdrs, timeout_s=2.5
            )
            if ok_p and data.get("ok"):
                p_items = list(data.get("items") or [])
                pulled.extend(p_items)
                peer_stats[pr["name"]] = {"ok": True, "items": len(p_items), "rtt_ms": rtt}
            else:
                peer_stats[pr["name"]] = {"ok": False, "error": data.get("error")}
        neo_res = (
            self.neocortex.write_slab(pulled, slab_tag="trinity_harvest")
            if pulled and self.root.exists()
            else {"ok": True, "written": 0, "skipped_unchanged": 0}
        )
        return {
            "ok": True,
            "pulled_total": len(pulled),
            "written": neo_res.get("written", 0),
            "skipped_unchanged": neo_res.get("skipped_unchanged", 0),
            "peers": peer_stats,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def trinity_drift_audit(self) -> dict[str, Any]:
        """3-Node Drift & Health Sentinel: compare core SHA-256, RSS, and TQuota health across fleet."""
        t0 = time.perf_counter()
        if not self.is_local_mounted():
            proxied = self._proxy_to_organ_hub("POST", "/v1/organ/trinity/drift-audit", {}, timeout_s=6.0)
            if proxied is not None:
                return proxied

        local_fp = self.local_node_fingerprint()
        nodes: dict[str, dict[str, Any]] = {local_fp["node_name"]: local_fp}
        peers, hdrs = _mesh_peers_and_headers()
        for pr in peers:
            ok_p, data, rtt = _peer_call_json(
                pr["endpoints"], "GET", "/v1/organ/node-fingerprint", headers=hdrs, timeout_s=3.0
            )
            if ok_p and data.get("ok"):
                data["rtt_ms"] = rtt
                nodes[pr["name"]] = data
            else:
                nodes[pr["name"]] = {"ok": False, "node_name": pr["name"], "error": data.get("error")}

        all_files: set[str] = set()
        for nd in nodes.values():
            if nd.get("ok") and isinstance(nd.get("core_hashes"), dict):
                all_files.update(nd["core_hashes"].keys())

        drifted: list[dict[str, Any]] = []
        for rel in sorted(all_files):
            per_node = {
                n: nd["core_hashes"].get(rel)
                for n, nd in nodes.items()
                if nd.get("ok") and isinstance(nd.get("core_hashes"), dict) and rel in nd["core_hashes"]
            }
            if len(set(per_node.values())) > 1:
                drifted.append({"file": rel, "hashes_prefix": {k: v[:12] for k, v in per_node.items()}})

        reachable_count = sum(1 for nd in nodes.values() if nd.get("ok"))
        all_rss_ok = all(nd.get("law2_rss_ok", True) for nd in nodes.values() if nd.get("ok"))
        coherent = (len(drifted) == 0) and (reachable_count >= 1)
        report = {
            "ok": True,
            "ts": _utc_now(),
            "coherent": coherent,
            "verdict": "TRINITY_COHERENT" if coherent else "DRIFT_DETECTED",
            "nodes_checked": len(nodes),
            "nodes_reachable": reachable_count,
            "all_law2_rss_ok": all_rss_ok,
            "files_compared": len(all_files),
            "drifted_files": drifted,
            "nodes": {
                n: {
                    "ok": nd.get("ok", False),
                    "os": nd.get("os"),
                    "rss_mib": nd.get("rss_mib"),
                    "tquota_ok": nd.get("tquota_ok"),
                    "rtt_ms": nd.get("rtt_ms", 0.0),
                    "sovereign_state": nd.get("sovereign_state"),
                }
                for n, nd in nodes.items()
            },
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        if self.is_local_mounted():
            try:
                _atomic_write_bytes(
                    self.root / "blackbox" / "morning_brief.json",
                    json.dumps(report, indent=2).encode("utf-8"),
                )
                self.blackbox.append_block(
                    [{
                        "kind": "trinity_drift_audit",
                        "node": platform.node(),
                        "verdict": report["verdict"],
                        "nodes_reachable": reachable_count,
                        "files_compared": len(all_files),
                        "drifted_count": len(drifted),
                    }],
                    node=platform.node(),
                )
            except OSError:
                pass
        return report

    def ensure_layout(self) -> None:
        for sub in ("neocortex", "cartridges", "gene-bank", "blackbox", "holo-shard3", "spore-kit", ".sovereign-key"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)

    def consolidate_nocturnal(
        self,
        *,
        chimera_repo: Path | None = None,
        dev_root: Path | None = None,
        tquota_admin_url: str = "http://127.0.0.1:12504",
        vsa_items: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Run complete NREM/REM batched consolidation onto Kioxia USB (low NAND wear)."""
        t0 = time.perf_counter()
        if not self.root.exists():
            return {"ok": False, "error": f"organ_not_mounted:{self.root}"}
        self.ensure_layout()
        sov = self.sovereign.initialize_split_key()

        # 1. Harvest VSA engrams from local CHIMERA stores + passed items
        harvested: list[dict[str, Any]] = list(vsa_items or [])
        home = Path.home()
        for db_cand in [
            home / ".chimera" / "vsa_memory.sqlite",
            home / ".local" / "share" / "chimera" / "vsa_memory.sqlite",
        ]:
            if db_cand.exists():
                try:
                    c = sqlite3.connect(f"file:{db_cand}?mode=ro", uri=True)
                    try:
                        for iid, dom, txt, blob, rew, upd in c.execute(
                            "SELECT item_id, domain, text, vsa_blob, reward, updated_at FROM vsa_items LIMIT 20000"
                        ):
                            harvested.append({
                                "item_id": iid,
                                "domain": dom,
                                "text": txt,
                                "vsa_blob": blob,
                                "reward": rew,
                                "ts": upd,
                                "source": "hippocampus_vsa",
                            })
                    finally:
                        c.close()
                except Exception:
                    pass

        # Also harvest mnemosyne / akashic json capsules
        for cap_dir in [
            Path("/mnt/chimera-dev/mnemosyne"),
            home / ".chimera",
            home / ".local" / "share" / "chimera",
        ]:
            if not cap_dir.exists():
                continue
            for jf in list(cap_dir.glob("*.json"))[:40]:
                try:
                    if jf.stat().st_size > 512_000:
                        continue
                    txt = jf.read_text(encoding="utf-8", errors="ignore")
                    if len(txt) >= 32:
                        harvested.append({
                            "item_id": f"cap:{cap_dir.name}:{jf.name}",
                            "domain": "mnemosyne",
                            "text": txt[:1600],
                            "source": "mnemosyne_capsule",
                        })
                except OSError:
                    continue

        neo_res = self.neocortex.write_slab(harvested, slab_tag="nrem")

        # 2. Snapshot TQuota Darwin Genome + MonitorLane into Gene Bank & Merkle Black-Box
        bb_events: list[dict[str, Any]] = []
        gb_res: dict[str, Any] = {"ok": True, "skipped": True}
        try:
            with urllib.request.urlopen(f"{tquota_admin_url}/api/darwin/invariant-gate", timeout=3) as r:
                gate = json.loads(r.read().decode("utf-8"))
            pg = gate.get("geminiPrismGate") or {}
            bb_events.append({
                "kind": "tquota_invariant_gate",
                "node": platform.node(),
                "ts": _utc_now(),
                "gatePass": gate.get("gatePass"),
                "prefixEditsObserved": pg.get("prefixEditsObserved"),
                "cacheHitPct": pg.get("cacheHitPct"),
                "monitorLane": pg.get("monitorLane"),
            })
            gb_res = self.gene_bank.record_fossil(
                genome_id=f"live_{platform.node()}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M')}",
                genome={
                    "effortMutationAllowed": pg.get("effortMutationAllowed", False),
                    "invariants": pg.get("invariants", {}),
                    "monitorLaneEnabled": True,
                },
                fitness=1.0 if gate.get("gatePass") else 0.2,
                outcome="healthy" if gate.get("gatePass") else "regression",
                summary=f"Nocturnal Darwin snapshot on {platform.node()}",
                metrics={"cacheHitPct": pg.get("cacheHitPct"), "prefixEdits": pg.get("prefixEditsObserved")},
            )
        except Exception as exc:
            bb_events.append({"kind": "tquota_probe_skipped", "node": platform.node(), "reason": str(exc)[:120]})

        bb_events.append({
            "kind": "organ_nocturnal_consolidation",
            "node": platform.node(),
            "ts": _utc_now(),
            "neocortex_written": neo_res.get("written", 0),
            "neocortex_total": neo_res.get("total_engrams", 0),
            "sovereign_state": sov.get("state"),
        })
        bb_res = self.blackbox.append_block(bb_events, node=platform.node())

        # 3. Physical HoloBackup GF(256) 3-Node Distributed Shard #3 (Shard #1 SSD + Shard #2 Win peers + Shard #3 USB)
        shard_files: list[Path] = []
        sd_dir = home / ".config" / "systemd" / "user"
        if sd_dir.exists():
            shard_files.extend(sorted(p for p in sd_dir.iterdir() if p.is_file() and p.suffix in (".service", ".timer", ".path")))
        for extra in [
            home / ".chimera" / "config.json",
            home / "DEV" / "Tqouta" / "local-relay" / "data" / "provider-policy-1.2.9.json",
        ]:
            if extra.is_file():
                shard_files.append(extra)
        holo_res = (
            self.holo.create_gf256_snapshot("svhome_infra", shard_files, distribute_to_peers=self.remote_proxy_enabled)
            if shard_files
            else {"ok": True, "skipped": True}
        )

        # 4. Cross-Node Synaptic Harvest + 3-Node Drift Sentinel + Hardware Release Seal
        peer_harvest = self.harvest_from_peers() if self.remote_proxy_enabled else {"ok": True, "skipped": True}
        drift_res = self.trinity_drift_audit() if self.remote_proxy_enabled else {"ok": True, "skipped": True}
        fp_local = self.local_node_fingerprint()
        seal_res = self.sovereign.sign_release_seal(
            fp_local.get("core_hashes") or {},
            label="trinity_nocturnal",
            metadata={"coherent": drift_res.get("coherent"), "nodes_reachable": drift_res.get("nodes_reachable")},
        )

        # 5. Export Portable Living Spore
        repo_path = chimera_repo or (home / "DEV" / "chimera-tp")
        spore_res = self.holo.export_portable_spore(
            chimera_repo=repo_path,
            neocortex_dir=self.neocortex.root,
            gene_bank_dir=self.gene_bank.root,
        )

        return {
            "ok": True,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "sovereign": sov,
            "neocortex": neo_res,
            "peer_harvest": peer_harvest,
            "gene_bank": gb_res,
            "blackbox": bb_res,
            "holo_shard3": holo_res,
            "drift_audit": drift_res,
            "release_seal": seal_res.get("seal") if seal_res.get("ok") else seal_res,
            "spore": spore_res,
        }

    def status(self) -> dict[str, Any]:
        if not self.is_local_mounted():
            proxied = self._proxy_to_organ_hub("GET", "/v1/organ/status", timeout_s=1.5)
            if proxied is not None:
                return proxied
        return {
            "ok": True,
            "engine": "chimera-kioxia-64g-organ-v2-trinity",
            "zero_local_llm": True,
            "sovereign": self.sovereign.status(),
            "neocortex": self.neocortex.status(),
            "cartridges": self.cartridges.list_cartridges(),
            "gene_bank": self.gene_bank.status(),
            "blackbox": self.blackbox.status(),
            "holo_spore": self.holo.status(),
            "latest_seal_id": (self.sovereign.latest_release_seal().get("seal") or {}).get("seal_id"),
        }

    def dispatch(self, action: str, **kwargs: Any) -> dict[str, Any]:
        act = str(action or "status").strip().lower()
        if act == "status":
            return self.status()
        if act == "node_fingerprint":
            return self.local_node_fingerprint()
        if act == "local_harvest":
            return self.local_harvest_payload(max_items=int(kwargs.get("max_items") or 64))
        if act == "holo_receive_shard":
            return self.holo.receive_remote_shard(
                snap_id=str(kwargs.get("snap_id") or ""),
                shard_idx=int(kwargs.get("shard_idx") or 2),
                shard_b64=str(kwargs.get("shard_b64") or ""),
                expected_blake2s=str(kwargs.get("expected_blake2s") or ""),
                origin_node=str(kwargs.get("origin_node") or ""),
            )
        if act == "holo_fetch_shard":
            return self.holo.fetch_remote_shard(
                snap_id=str(kwargs.get("snap_id") or ""),
                shard_idx=int(kwargs.get("shard_idx") or 2),
            )
        if act == "sovereign_unlock":
            return self.sovereign.unlock(reason=str(kwargs.get("reason") or "api"))
        if act == "sovereign_lock":
            return self.sovereign.lock_deadman(reason=str(kwargs.get("reason") or "api_deadman"))
        if act == "sovereign_init":
            return self.sovereign.initialize_split_key()
        if act == "pain_check":
            cand = str(kwargs.get("candidate") or "")
            rel_p = list(kwargs.get("rel_paths") or [])
            thr = float(kwargs.get("threshold") or 0.66)
            # Fast local constitutional check first (< 0.05 ms); if remote node, also consult svhome VSA repellers
            local_res = self.pain_guard.check(cand, rel_paths=rel_p, vsa_threshold=thr)
            if not self.is_local_mounted() and not local_res.get("veto") and not local_res.get("skipped_reason"):
                rem = self._proxy_to_organ_hub(
                    "POST",
                    "/v1/organ/pain-check",
                    {"candidate": cand[:1600], "rel_paths": rel_p, "threshold": thr},
                    timeout_s=float(kwargs.get("timeout_s") or 0.35),
                )
                if rem is not None and rem.get("ok"):
                    return rem
            return local_res
        if act == "seal_sign":
            if not self.is_local_mounted():
                prox = self._proxy_to_organ_hub("POST", "/v1/organ/seal/sign", kwargs, timeout_s=3.0)
                if prox is not None:
                    return prox
            f_hashes = kwargs.get("file_hashes")
            if not isinstance(f_hashes, dict) or not f_hashes:
                f_hashes = self.local_node_fingerprint().get("core_hashes") or {}
            res = self.sovereign.sign_release_seal(
                f_hashes,
                label=str(kwargs.get("label") or "trinity_release"),
                metadata=dict(kwargs.get("metadata") or {}),
            )
            if res.get("ok") and self.is_local_mounted():
                seal = res["seal"]
                self.blackbox.append_block(
                    [{
                        "kind": "hardware_release_seal",
                        "node": platform.node(),
                        "seal_id": seal["seal_id"],
                        "label": seal["label"],
                        "key_fingerprint": seal["key_fingerprint"],
                        "manifest_blake2s": seal["manifest_blake2s"][:24],
                        "signature_prefix": seal["signature"][:24],
                    }],
                    node=platform.node(),
                )
            return res
        if act == "seal_verify":
            if not self.is_local_mounted():
                prox = self._proxy_to_organ_hub("POST", "/v1/organ/seal/verify", kwargs, timeout_s=2.0)
                if prox is not None:
                    return prox
            seal_obj = kwargs.get("seal")
            if not isinstance(seal_obj, dict):
                latest = self.sovereign.latest_release_seal()
                if not latest.get("ok"):
                    return latest
                seal_obj = latest["seal"]
            return self.sovereign.verify_release_seal(seal_obj)
        if act == "seal_latest":
            if not self.is_local_mounted():
                prox = self._proxy_to_organ_hub("GET", "/v1/organ/seal/latest", timeout_s=1.5)
                if prox is not None:
                    return prox
            return self.sovereign.latest_release_seal()
        if act == "trinity_harvest":
            if not self.is_local_mounted():
                prox = self._proxy_to_organ_hub("POST", "/v1/organ/trinity/harvest", {}, timeout_s=5.0)
                if prox is not None:
                    return prox
            return self.harvest_from_peers()
        if act == "trinity_drift_audit":
            return self.trinity_drift_audit()

        # Sovereign Read-Only Vault Freeze enforcement on sensitive mutations when USB is locked/absent
        if act in ("consolidate", "holo_snapshot") and self.sovereign.is_readonly_frozen():
            return {
                "ok": False,
                "status": 423,
                "error": "sovereign_readonly_freeze",
                "state": self.sovereign.status().get("state"),
                "detail": "Organ is in Sovereign Read-Only Freeze while physical Kioxia USB is locked/absent.",
            }

        if act == "neocortex_flush":
            return self.neocortex.write_slab(
                list(kwargs.get("items") or []),
                slab_tag=str(kwargs.get("slab_tag") or "api"),
            )
        if act == "neocortex_recall":
            if not self.is_local_mounted():
                prox = self._proxy_to_organ_hub("POST", "/v1/organ/neocortex/recall", kwargs, timeout_s=2.0)
                if prox is not None:
                    return prox
            return self.neocortex.recall(
                str(kwargs.get("query") or ""),
                top_k=int(kwargs.get("top_k") or 8),
                domain=kwargs.get("domain"),
                min_similarity=float(kwargs.get("min_similarity") or 0.505),
            )
        if act == "cartridge_build":
            if self.root == DEFAULT_ORGAN_ROOT:
                from .zygote_worker import try_zygote_offload

                off = try_zygote_offload(
                    "organ_cartridge_build",
                    {
                        "organ_root": str(self.root),
                        "name": str(kwargs.get("name") or "default"),
                        "source_dirs": [str(d) for d in (kwargs.get("source_dirs") or [])],
                        "max_files": int(kwargs.get("max_files") or 2500),
                        "build_squashfs": bool(kwargs.get("build_squashfs", False)),
                    },
                    timeout_s=300.0,
                )
                if off is not None:
                    return off
            return self.cartridges.build_cartridge(
                str(kwargs.get("name") or "default"),
                list(kwargs.get("source_dirs") or []),
                max_files=int(kwargs.get("max_files") or 2500),
                build_squashfs=bool(kwargs.get("build_squashfs", False)),
            )
        if act == "cartridge_query":
            if not self.is_local_mounted():
                prox = self._proxy_to_organ_hub("POST", "/v1/organ/cartridge/query", kwargs, timeout_s=3.5)
                if prox is not None:
                    return prox
            return self.cartridges.query(
                str(kwargs.get("query") or ""),
                cartridge=kwargs.get("cartridge"),
                top_k=int(kwargs.get("top_k") or 6),
            )
        if act == "gene_record":
            return self.gene_bank.record_fossil(
                genome_id=str(kwargs.get("genome_id") or f"g_{int(time.time())}"),
                genome=dict(kwargs.get("genome") or {}),
                fitness=float(kwargs.get("fitness", 0.5)),
                outcome=str(kwargs.get("outcome") or "promoted"),
                summary=str(kwargs.get("summary") or ""),
                metrics=dict(kwargs.get("metrics") or {}),
            )
        if act == "gene_repeller_check":
            if not self.is_local_mounted():
                prox = self._proxy_to_organ_hub("POST", "/v1/organ/gene-bank/repeller", kwargs, timeout_s=1.0)
                if prox is not None:
                    return prox
            return self.gene_bank.check_repeller(
                str(kwargs.get("candidate") or ""),
                threshold=float(kwargs.get("threshold") or 0.60),
            )
        if act == "gene_best_ancestor":
            if not self.is_local_mounted():
                prox = self._proxy_to_organ_hub("GET", "/v1/organ/gene-bank/best", timeout_s=1.5)
                if prox is not None:
                    return prox
            return self.gene_bank.best_ancestor()
        if act == "blackbox_append":
            return self.blackbox.append_block(
                list(kwargs.get("events") or []),
                node=str(kwargs.get("node") or platform.node()),
            )
        if act == "blackbox_verify":
            if not self.is_local_mounted():
                prox = self._proxy_to_organ_hub("GET", "/v1/organ/blackbox/verify", timeout_s=1.5)
                if prox is not None:
                    return prox
            return self.blackbox.verify_chain()
        if act == "consolidate":
            if self.root == DEFAULT_ORGAN_ROOT:
                from .zygote_worker import try_zygote_offload

                off = try_zygote_offload(
                    "organ_consolidate",
                    {
                        "organ_root": str(self.root),
                        "chimera_repo": str(kwargs["chimera_repo"]) if kwargs.get("chimera_repo") else None,
                        "vsa_items": kwargs.get("vsa_items"),
                    },
                    timeout_s=180.0,
                )
                if off is not None:
                    return off
            return self.consolidate_nocturnal(
                chimera_repo=Path(kwargs["chimera_repo"]) if kwargs.get("chimera_repo") else None,
                vsa_items=kwargs.get("vsa_items"),
            )
        if act == "memory_immortal":
            from .zygote_worker import zygote_health_status

            return zygote_health_status()
        if act == "memory_purge":
            from .zygote_worker import purge_process_memory

            return purge_process_memory(aggressive=bool(kwargs.get("aggressive", True)))
        if act == "holo_verify":
            if not self.is_local_mounted():
                qs_sid = f"?snap_id={urllib.parse.quote(str(kwargs['snap_id']))}" if kwargs.get("snap_id") else ""
                prox = self._proxy_to_organ_hub("GET", f"/v1/organ/holo/verify{qs_sid}", timeout_s=4.0)
                if prox is not None:
                    return prox
            return self.holo.verify_gf256_snapshot(
                snap_id=kwargs.get("snap_id"),
                verify_remote_pair=bool(kwargs.get("verify_remote_pair", True)),
            )
        return {"ok": False, "error": f"unknown_organ_action:{act}"}


_SHARED_ORGAN_LOCK = threading.Lock()
_SHARED_ORGAN: KioxiaPhysicalOrgan | None = None


def get_shared_kioxia_organ() -> KioxiaPhysicalOrgan:
    global _SHARED_ORGAN
    with _SHARED_ORGAN_LOCK:
        if _SHARED_ORGAN is None:
            _SHARED_ORGAN = KioxiaPhysicalOrgan()
        return _SHARED_ORGAN
