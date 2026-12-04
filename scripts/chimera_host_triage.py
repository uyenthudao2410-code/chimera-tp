#!/usr/bin/env python3
"""CHIMERA-ONE Reversible Windows Workstation Triage CLI (Law 1, 2, 6, 7).

Usage:
    python scripts/chimera_host_triage.py --dry-run
    python scripts/chimera_host_triage.py --apply-safe
    python scripts/chimera_host_triage.py --rollback ~/.chimera/host_triage_backup_<ts>.json

Design guarantees:
  - Default mode is ``--dry-run``: captures live A/B baseline and writes an atomic
    rollback manifest without mutating any Windows service, registry key, or task.
  - Admin-only OS mutations (SearchIndexer E:\\DRIVE Include=0, Windows Services
    Auto -> Manual, Logon Scheduled Tasks) are NEVER mutated silently; this CLI
    renders exact, auditable elevated PowerShell apply + rollback scripts instead.
  - Zero PowerShell polling; every optional Windows subprocess uses
    ``CREATE_NO_WINDOW`` to uphold the Zero-Console-Popup invariant.
"""

from __future__ import annotations

import argparse
import csv
import ctypes
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any, Protocol

# Ensure repository root is importable when invoked as `python scripts/chimera_host_triage.py`.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from chimera_tp.platform.boot_conductor import (
    BootWaveManifest,
    QuiescenceGate,
    probe_disk_performance,
    probe_memory_status,
    probe_pdh_disk_queue,
)

# ---------------------------------------------------------------------------
# Safety Lists & Forensic Target Definitions
# ---------------------------------------------------------------------------

SCHEMA_VERSION = "1.0"
_WIN_CREATE_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

CHROMIUM_PROCESS_NAMES: frozenset[str] = frozenset(
    {
        "chrome.exe",
        "msedge.exe",
        "msedgewebview2.exe",
        "antigravity.exe",
        "electron.exe",
        "code.exe",
        "teams.exe",
        "ms-teams.exe",
        "zalo.exe",
        "chatgpt.exe",
    }
)

# Never recommend disabling/manualizing core OS, security, GPU display, or mesh services.
PROTECTED_SERVICES: frozenset[str] = frozenset(
    {
        "tailscale",
        "windefend",
        "mdcoresvc",
        "nvdisplay.containerlocalsystem",
        "rstmwservice",
        "eventlog",
        "rpcss",
        "dhcp",
        "dnscache",
        "mpssvc",
        "bfe",
        "w32time",
        "schedule",
        "lanmanworkstation",
        "profsvc",
        "wsearch",
        "bits",
        "cryptsvc",
        "dcomlaunch",
        "gpsvc",
        "lsass",
        "plugplay",
        "power",
        "samss",
        "systemeventsbroker",
        "usermgr",
    }
)

# Primary Phase-0 Auto -> Manual candidates verified in the forensic boot audit.
TARGET_AUTO_TO_MANUAL_SERVICES: tuple[dict[str, str], ...] = (
    {
        "name": "MuMuPlayerRemoteService",
        "reason": "Android emulator remote helper; not required at boot T+0s.",
    },
    {
        "name": "FirebirdGuardianDefaultInstance",
        "reason": "Firebird DB guardian (fbguard.exe); start on demand instead of T+0s boot storm.",
    },
    {
        "name": "FirebirdServerDefaultInstance",
        "reason": "Firebird DB engine; start on demand instead of T+0s boot storm.",
    },
    {
        "name": "GamingServices",
        "reason": "Xbox/Gaming background service burning boot I/O on a workstation.",
    },
    {
        "name": "GamingServicesNet",
        "reason": "Xbox/Gaming network helper; start on demand.",
    },
    {
        "name": "TeamViewer",
        "reason": "Remote desktop agent unnecessary at T+0s when Tailscale is active.",
    },
    {
        "name": "BkavCATokenManagerService",
        "reason": "USB token signing service; start manually only when signing documents.",
    },
)

# Advisory DB/VM services audited at T+0s (reported in baseline, NOT auto-changed without Ghost-Port check).
ADVISORY_BOOT_SERVICES: tuple[str, ...] = (
    "postgresql-x64-18",
    "sta-finance-postgres",
    "SQLWriter",
    "AdskLicensingService",
    "FlexNet Licensing Service 64",
    "CoworkVMService",
    "CodexSandboxService",
    "vmms",
    "WSLService",
    "Cloudflared",
)

# Duplicate / logon-storm Scheduled Tasks targeted for Phase-0 disable (elevated PS1).
TARGET_DUPLICATE_LOGON_TASKS: tuple[dict[str, str], ...] = (
    {
        "pattern": "BkavCA Config",
        "reason": "Spawns JavaTool.exe JVM at logon despite StartupApproved disable.",
    },
    {
        "pattern": "BkavCA Token Manager",
        "reason": "Bypasses StartupApproved at logon; start on demand when signing.",
    },
    {
        "pattern": "certreg Agent",
        "reason": "Certificate helper firing at logon storm T+105s.",
    },
    {
        "pattern": "OneDrive Startup Task",
        "reason": "Duplicates HKCU\\Run\\OneDrive and causes double-trigger sync storm on E:.",
    },
    {
        "pattern": "GoogleUpdaterTaskUser",
        "reason": "Stale/duplicate per-version Google updater tasks firing at logon.",
    },
)

GHOST_PORT_TASK_PATTERNS: tuple[str, ...] = (
    "RicohMP3352_",
    "LavitakLoopback8780",
    "STA-HR-Gateway-Local",
    "windows-mcp-server",
)

REQUIRED_ANTIGRAVITY_IGNORE_RULES: tuple[str, ...] = (
    "tasks/*.json",
    "tasks/*.xml",
    "tasks/*.jsonl",
    "tasks/*.zip",
    "tasks/*.pdf",
    ".chimera_cold_backing/",
)

STARTUP_APPROVED_PATHS: tuple[tuple[str, str], ...] = (
    ("HKCU", r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"),
    ("HKCU", r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"),
    ("HKLM", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"),
    ("HKLM", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"),
)

SERVICE_START_LABELS: dict[int, str] = {
    0: "Boot",
    1: "System",
    2: "Auto",
    3: "Manual",
    4: "Disabled",
}


# ---------------------------------------------------------------------------
# Pure Helpers & Registry Abstraction (Enables Zero-Mutation Testing)
# ---------------------------------------------------------------------------


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sha256_json(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Single-shot exclusive create avoids CPython tempfile.mkstemp() 2^31 retry hang
    # when Windows AppContainer blocks CreateFile despite os.access(W_OK) == True.
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp"
    try:
        with open(tmp_path, "x", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


def decode_startup_approved_bytes(raw: bytes) -> dict[str, Any]:
    """Decode Windows Explorer 12-byte StartupApproved REG_BINARY value.

    Verified against live Windows 11 StartupApproved values:
      - byte[0] even (0x02, 0x06): ENABLED
      - byte[0] odd  (0x03, 0x07): DISABLED (bytes 4..11 carry disabled FILETIME)
    """
    if not raw:
        return {"enabled": None, "status": "empty", "raw_hex": ""}
    first = raw[0]
    enabled = (first & 1) == 0
    return {
        "enabled": enabled,
        "status": "enabled" if enabled else "disabled",
        "flag_byte": f"0x{first:02x}",
        "raw_hex": raw.hex(),
    }


def make_disabled_startup_approved_bytes() -> bytes:
    """Return canonical 12-byte StartupApproved DISABLED payload (0x03 + zeroed FILETIME)."""
    return bytes([0x03]) + bytes(11)


def is_user_admin() -> bool:
    if sys.platform != "win32":
        return bool(getattr(os, "geteuid", lambda: 1)() == 0)
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


class StartupApprovedStore(Protocol):
    """Minimal abstraction for reading/writing HKCU StartupApproved REG_BINARY entries."""

    def read_binary(self, hive: str, subkey: str, value_name: str) -> bytes | None: ...

    def write_binary(self, hive: str, subkey: str, value_name: str, data: bytes) -> None: ...


class WinRegStartupApprovedStore:
    """Real Win32 winreg implementation for HKCU StartupApproved safe edits/rollbacks."""

    @staticmethod
    def _root_for(hive: str) -> Any:
        import winreg

        if hive == "HKCU":
            return winreg.HKEY_CURRENT_USER
        if hive == "HKLM":
            return winreg.HKEY_LOCAL_MACHINE
        raise ValueError(f"Unsupported registry hive: {hive!r}")

    def read_binary(self, hive: str, subkey: str, value_name: str) -> bytes | None:
        import winreg

        root = self._root_for(hive)
        try:
            with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ) as key:
                val, reg_type = winreg.QueryValueEx(key, value_name)
                if reg_type == winreg.REG_BINARY and isinstance(val, bytes):
                    return val
                return None
        except OSError:
            return None

    def write_binary(self, hive: str, subkey: str, value_name: str, data: bytes) -> None:
        import winreg

        if hive != "HKCU":
            raise PermissionError("Safe user triage never writes to HKLM; use elevated PowerShell script.")
        root = self._root_for(hive)
        with winreg.OpenKey(root, subkey, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, value_name, 0, winreg.REG_BINARY, bytes(data))


# ---------------------------------------------------------------------------
# Live A/B Baseline Collectors (Zero-Subprocess Primary, Safe Fallbacks)
# ---------------------------------------------------------------------------


def probe_processes_toolhelp() -> dict[str, Any]:
    """Count total processes and Chromium/Electron/WebView2 processes via Win32 Toolhelp32."""
    if sys.platform != "win32":
        total = 0
        chromium: dict[str, int] = {}
        try:
            for entry in os.listdir("/proc"):
                if not entry.isdigit():
                    continue
                total += 1
                try:
                    comm = Path(f"/proc/{entry}/comm").read_text(encoding="utf-8", errors="ignore").strip().lower()
                except OSError:
                    continue
                if any(tok in comm for tok in ("chrom", "electron", "edge", "webview", "code")):
                    chromium[comm] = chromium.get(comm, 0) + 1
            return {
                "measured": True,
                "source": "procfs",
                "total_processes": total,
                "chromium_total": sum(chromium.values()),
                "chromium_breakdown": chromium,
            }
        except Exception as exc:
            return {
                "measured": False,
                "source": "procfs",
                "error": str(exc),
                "total_processes": None,
                "chromium_total": None,
                "chromium_breakdown": {},
            }

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_uint32),
            ("cntUsage", ctypes.c_uint32),
            ("th32ProcessID", ctypes.c_uint32),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", ctypes.c_uint32),
            ("cntThreads", ctypes.c_uint32),
            ("th32ParentProcessID", ctypes.c_uint32),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_uint32),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    k32.Process32FirstW.restype = ctypes.c_int
    k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
    k32.Process32NextW.restype = ctypes.c_int
    k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
    k32.CloseHandle.restype = ctypes.c_int
    k32.CloseHandle.argtypes = [ctypes.c_void_p]

    invalid_handle = (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1
    snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if snap is None or int(snap) == invalid_handle:
        return {
            "measured": False,
            "source": "toolhelp32",
            "error_code": ctypes.get_last_error(),
            "total_processes": None,
            "chromium_total": None,
            "chromium_breakdown": {},
        }

    total = 0
    chromium: dict[str, int] = {}
    try:
        pe = _PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if k32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                total += 1
                exe = str(pe.szExeFile).lower()
                if exe in CHROMIUM_PROCESS_NAMES:
                    chromium[exe] = chromium.get(exe, 0) + 1
                if not k32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        k32.CloseHandle(snap)

    note = "restricted_container_or_sandbox" if total <= 5 else "full_host_snapshot"
    return {
        "measured": True,
        "source": "toolhelp32",
        "visibility_note": note,
        "total_processes": total,
        "chromium_total": sum(chromium.values()),
        "chromium_breakdown": chromium,
    }


def probe_startup_approved() -> dict[str, Any]:
    """Read Windows StartupApproved & StartupFolder entries via winreg (0 subprocesses)."""
    out: dict[str, Any] = {
        "measured": sys.platform == "win32",
        "trees": {},
        "enabled_count": 0,
        "disabled_count": 0,
        "startup_folder_files": [],
    }
    if sys.platform != "win32":
        return out

    import winreg

    roots = {"HKCU": winreg.HKEY_CURRENT_USER, "HKLM": winreg.HKEY_LOCAL_MACHINE}
    for hive, subkey in STARTUP_APPROVED_PATHS:
        tree_key = f"{hive}\\{subkey}"
        entries: dict[str, Any] = {}
        try:
            with winreg.OpenKey(roots[hive], subkey, 0, winreg.KEY_READ) as key:
                idx = 0
                while True:
                    try:
                        name, val, reg_type = winreg.EnumValue(key, idx)
                        idx += 1
                    except OSError:
                        break
                    if reg_type == winreg.REG_BINARY and isinstance(val, bytes):
                        decoded = decode_startup_approved_bytes(val)
                        entries[name] = decoded
                        if decoded["enabled"] is True:
                            out["enabled_count"] += 1
                        elif decoded["enabled"] is False:
                            out["disabled_count"] += 1
            out["trees"][tree_key] = {"measured": True, "entries": entries}
        except PermissionError as exc:
            out["trees"][tree_key] = {"measured": False, "access_denied": True, "error": str(exc), "entries": {}}
        except FileNotFoundError:
            out["trees"][tree_key] = {"measured": True, "missing": True, "entries": {}}
        except OSError as exc:
            out["trees"][tree_key] = {"measured": False, "error": str(exc), "entries": {}}

    # Inspect user Startup folder items without executing anything
    appdata = os.environ.get("APPDATA")
    if appdata:
        startup_dir = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
        try:
            if startup_dir.exists():
                out["startup_folder_files"] = sorted(
                    p.name for p in startup_dir.iterdir() if p.is_file() and p.name.lower() != "desktop.ini"
                )
        except OSError:
            pass

    return out


def probe_non_ms_auto_services() -> dict[str, Any]:
    """Enumerate HKLM\\SYSTEM\\CurrentControlSet\\Services for non-MS Auto-start services."""
    out: dict[str, Any] = {
        "measured": False,
        "source": "winreg_services",
        "target_services": {},
        "advisory_services": {},
        "non_ms_auto_services": [],
        "total_auto_win32_services": 0,
    }
    if sys.platform != "win32":
        return out

    import winreg

    target_names = {item["name"].lower(): item["name"] for item in TARGET_AUTO_TO_MANUAL_SERVICES}
    advisory_names = {name.lower(): name for name in ADVISORY_BOOT_SERVICES}

    def _read_service(svc_name: str) -> dict[str, Any] | None:
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                rf"SYSTEM\CurrentControlSet\Services\{svc_name}",
                0,
                winreg.KEY_READ,
            ) as sk:
                try:
                    start_val = int(winreg.QueryValueEx(sk, "Start")[0])
                except OSError:
                    return None
                try:
                    svc_type = int(winreg.QueryValueEx(sk, "Type")[0])
                except OSError:
                    svc_type = 0
                try:
                    image_path = str(winreg.QueryValueEx(sk, "ImagePath")[0])
                except OSError:
                    image_path = ""
                try:
                    display_name = str(winreg.QueryValueEx(sk, "DisplayName")[0])
                except OSError:
                    display_name = svc_name
                try:
                    delayed = int(winreg.QueryValueEx(sk, "DelayedAutostart")[0])
                except OSError:
                    delayed = 0
                return {
                    "name": svc_name,
                    "display_name": display_name,
                    "start": start_val,
                    "start_label": SERVICE_START_LABELS.get(start_val, str(start_val)),
                    "delayed_autostart": bool(delayed),
                    "type": svc_type,
                    "image_path": image_path,
                    "protected": svc_name.lower() in PROTECTED_SERVICES,
                }
        except OSError:
            return None

    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Services",
            0,
            winreg.KEY_READ,
        ) as root_key:
            sub_count, _, _ = winreg.QueryInfoKey(root_key)
            out["measured"] = True
            for i in range(sub_count):
                try:
                    svc_name = winreg.EnumKey(root_key, i)
                except OSError:
                    continue
                low = svc_name.lower()
                info = _read_service(svc_name)
                if info is None:
                    continue
                if low in target_names:
                    out["target_services"][target_names[low]] = info
                if low in advisory_names:
                    out["advisory_services"][advisory_names[low]] = info
                # Win32 own/share service with Auto start (Start == 2)
                is_win32_svc = bool(info["type"] & 0x30)
                if is_win32_svc and info["start"] == 2:
                    out["total_auto_win32_services"] += 1
                    img_low = info["image_path"].lower()
                    is_core_ms = (
                        "svchost.exe" in img_low
                        or img_low.startswith(r"%systemroot%\system32")
                        or img_low.startswith(r"c:\windows\system32")
                        or img_low.startswith(r'"c:\windows\system32')
                        or img_low.startswith(r"c:\windows\servicing")
                        or img_low.startswith(r"c:\programdata\microsoft\windows defender")
                    )
                    if not is_core_ms:
                        out["non_ms_auto_services"].append(info)
    except PermissionError as exc:
        out["access_denied"] = True
        out["error"] = str(exc)
        # Even when full enumeration is restricted, probe known target keys directly.
        for item in TARGET_AUTO_TO_MANUAL_SERVICES:
            info = _read_service(item["name"])
            if info is not None:
                out["measured"] = True
                out["target_services"][item["name"]] = info
        for adv in ADVISORY_BOOT_SERVICES:
            info = _read_service(adv)
            if info is not None:
                out["measured"] = True
                out["advisory_services"][adv] = info
    except OSError as exc:
        out["error"] = str(exc)

    out["non_ms_auto_services"].sort(key=lambda item: item["name"].lower())
    return out


def probe_scheduled_tasks(*, allow_schtasks_fallback: bool = True) -> dict[str, Any]:
    """Inspect Windows Scheduled Tasks via TaskCache registry (0 subprocesses) or schtasks fallback."""
    out: dict[str, Any] = {
        "measured": False,
        "source": "none",
        "total_tasks": 0,
        "matched_duplicate_targets": [],
        "matched_ghost_port_candidates": [],
    }
    if sys.platform != "win32":
        return out

    all_task_names: list[dict[str, Any]] = []

    # 1) Try pure winreg TaskCache\Tree traversal first (zero subprocesses)
    try:
        import winreg

        def _walk_tree(subkey: str, prefix: str = "") -> None:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey, 0, winreg.KEY_READ) as key:
                n_sub, _, _ = winreg.QueryInfoKey(key)
                for idx in range(n_sub):
                    child = winreg.EnumKey(key, idx)
                    full_name = f"{prefix}\\{child}"
                    all_task_names.append({"name": full_name, "status": "registered"})
                    try:
                        _walk_tree(f"{subkey}\\{child}", full_name)
                    except OSError:
                        pass

        _walk_tree(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Schedule\TaskCache\Tree")
        out["measured"] = True
        out["source"] = "winreg_taskcache"
    except PermissionError as exc:
        out["registry_access_denied"] = True
        out["registry_error"] = str(exc)
    except OSError as exc:
        out["registry_error"] = str(exc)

    # 2) Optional fallback to schtasks.exe with CREATE_NO_WINDOW if registry was blocked
    if not out["measured"] and allow_schtasks_fallback:
        try:
            proc = subprocess.run(
                ["schtasks.exe", "/Query", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=6.0,
                creationflags=_WIN_CREATE_NO_WINDOW,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                seen: set[str] = set()
                for row in csv.reader(io.StringIO(proc.stdout)):
                    if not row:
                        continue
                    tname = row[0].strip()
                    if not tname or tname in seen:
                        continue
                    seen.add(tname)
                    status = row[2].strip() if len(row) > 2 else "unknown"
                    all_task_names.append({"name": tname, "status": status})
                out["measured"] = True
                out["source"] = "schtasks_csv"
            else:
                out["schtasks_returncode"] = proc.returncode
                out["schtasks_stderr"] = (proc.stderr or "").strip()[:200]
        except Exception as exc:
            out["schtasks_error"] = str(exc)

    out["total_tasks"] = len(all_task_names)
    for task in all_task_names:
        tlow = task["name"].lower()
        for target in TARGET_DUPLICATE_LOGON_TASKS:
            if target["pattern"].lower() in tlow:
                out["matched_duplicate_targets"].append(
                    {
                        "name": task["name"],
                        "status": task["status"],
                        "pattern": target["pattern"],
                        "reason": target["reason"],
                    }
                )
                break
        for gpat in GHOST_PORT_TASK_PATTERNS:
            if gpat.lower() in tlow:
                out["matched_ghost_port_candidates"].append(
                    {"name": task["name"], "status": task["status"], "pattern": gpat}
                )
                break

    return out


def probe_search_indexer_e_rules() -> dict[str, Any]:
    """Inspect Windows SearchIndexer CrawlScopeManager rules targeting drive E:."""
    out: dict[str, Any] = {
        "measured": False,
        "access_denied": False,
        "rules_root": r"HKLM\SOFTWARE\Microsoft\Windows Search\CrawlScopeManager\Windows\SystemIndex",
        "e_drive_rules": [],
    }
    if sys.platform != "win32":
        return out

    import winreg

    subtrees = (
        r"SOFTWARE\Microsoft\Windows Search\CrawlScopeManager\Windows\SystemIndex\WorkingSetRules",
        r"SOFTWARE\Microsoft\Windows Search\CrawlScopeManager\Windows\SystemIndex\DefaultRules",
    )
    any_ok = False
    for tree in subtrees:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, tree, 0, winreg.KEY_READ) as key:
                any_ok = True
                n_sub, _, _ = winreg.QueryInfoKey(key)
                for idx in range(n_sub):
                    sub = winreg.EnumKey(key, idx)
                    try:
                        with winreg.OpenKey(key, sub, 0, winreg.KEY_READ) as rkey:
                            url = str(winreg.QueryValueEx(rkey, "URL")[0])
                            try:
                                include = int(winreg.QueryValueEx(rkey, "Include")[0])
                            except OSError:
                                include = None
                            ulow = url.lower()
                            if "file:///e:" in ulow or ulow.startswith("e:\\") or "\\e:\\" in ulow:
                                out["e_drive_rules"].append(
                                    {
                                        "tree": tree.rsplit("\\", 1)[-1],
                                        "subkey": sub,
                                        "url": url,
                                        "include": include,
                                    }
                                )
                    except OSError:
                        continue
        except PermissionError as exc:
            out["access_denied"] = True
            out["error"] = str(exc)
        except OSError as exc:
            out["error"] = str(exc)

    out["measured"] = any_ok
    return out


def probe_antigravity_ignore(repo_root: Path) -> dict[str, Any]:
    """Check whether .antigravityignore exists and excludes all high-churn patterns."""
    ignore_path = repo_root / ".antigravityignore"
    if not ignore_path.exists():
        return {
            "exists": False,
            "path": str(ignore_path),
            "missing_rules": list(REQUIRED_ANTIGRAVITY_IGNORE_RULES),
            "compliant": False,
        }
    lines = {
        ln.strip()
        for ln in ignore_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    }
    missing = [rule for rule in REQUIRED_ANTIGRAVITY_IGNORE_RULES if rule not in lines]
    return {
        "exists": True,
        "path": str(ignore_path),
        "missing_rules": missing,
        "compliant": len(missing) == 0,
    }


def capture_baseline(
    *,
    repo_root: Path | None = None,
    allow_schtasks_fallback: bool = True,
) -> dict[str, Any]:
    """Capture a complete live A/B workstation baseline JSON structure."""
    root = repo_root or _REPO_ROOT
    gate = QuiescenceGate(consecutive_samples=1, cpu_bootstrap_window_s=0.08)
    snap = gate.sample()
    disk_perf = probe_disk_performance()
    pdh_queue = probe_pdh_disk_queue()
    mem = probe_memory_status()

    return {
        "schema_version": SCHEMA_VERSION,
        "captured_at_utc": _utc_now_iso(),
        "hostname": socket.gethostname(),
        "platform": sys.platform,
        "python_version": sys.version.split()[0],
        "is_admin": is_user_admin(),
        "cpu_and_memory": {
            "cpu_pct": snap.cpu_pct,
            "cpu_measured": snap.cpu_measured,
            "disk_queue": snap.disk_queue,
            "disk_queue_measured": snap.disk_queue_measured,
            "disk_queue_source": snap.disk_queue_source,
            "pdh_disk_queue": pdh_queue,
            "user_idle_s": snap.user_idle_s,
            **mem,
        },
        "disk_performance": disk_perf,
        "processes": probe_processes_toolhelp(),
        "startup_approved": probe_startup_approved(),
        "scheduled_tasks": probe_scheduled_tasks(allow_schtasks_fallback=allow_schtasks_fallback),
        "non_ms_auto_services": probe_non_ms_auto_services(),
        "search_indexer_e_rules": probe_search_indexer_e_rules(),
        "antigravity_ignore": probe_antigravity_ignore(root),
        "boot_waves_plan": BootWaveManifest.default_win_desktop_manifest().to_dict(),
    }


# ---------------------------------------------------------------------------
# Triage Plan & Elevated PowerShell Generator (Apply + Rollback)
# ---------------------------------------------------------------------------


def build_triage_plan(baseline: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    """Derive exact reversible user-safe actions and Admin-only elevated PS1 actions."""
    safe_actions: list[dict[str, Any]] = []
    admin_actions: list[dict[str, Any]] = []

    # 1) User-safe Action A: ensure .antigravityignore rules exist
    ig = baseline.get("antigravity_ignore", {})
    if not ig.get("compliant", False):
        safe_actions.append(
            {
                "id": "ensure_antigravityignore",
                "kind": "antigravity_ignore",
                "path": str(repo_root / ".antigravityignore"),
                "missing_rules": list(ig.get("missing_rules", REQUIRED_ANTIGRAVITY_IGNORE_RULES)),
                "reason": "Prevent language_server.exe from scanning 12.3 GB / 5.6M metadata ops under tasks/ & .chimera_cold_backing/.",
            }
        )

    # 2) User-safe Action B: disable stale duplicate GoogleUpdaterTaskUser* entries in HKCU StartupApproved\Run
    sa_trees = baseline.get("startup_approved", {}).get("trees", {})
    hkcu_run_key = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
    hkcu_run_entries = sa_trees.get(hkcu_run_key, {}).get("entries", {})
    enabled_google_updaters = sorted(
        name
        for name, info in hkcu_run_entries.items()
        if name.startswith("GoogleUpdaterTaskUser") and info.get("enabled") is True
    )
    if len(enabled_google_updaters) > 1:
        # Keep the lexicographically newest version enabled; disable older duplicates safely.
        for stale_name in enabled_google_updaters[:-1]:
            safe_actions.append(
                {
                    "id": f"disable_stale_startup_{stale_name}",
                    "kind": "hkcu_startup_approved_disable",
                    "hive": "HKCU",
                    "subkey": r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run",
                    "value_name": stale_name,
                    "previous_raw_hex": hkcu_run_entries[stale_name]["raw_hex"],
                    "reason": "Stale duplicate GoogleUpdater entry superseded by newer updater version.",
                }
            )

    # 3) Admin-only Action A: SearchIndexer E:\DRIVE Include=0
    e_rules = baseline.get("search_indexer_e_rules", {}).get("e_drive_rules", [])
    include_e_rules = [r for r in e_rules if r.get("include") == 1]
    admin_actions.append(
        {
            "id": "search_indexer_exclude_e_drive",
            "kind": "search_indexer_e_drive",
            "observed_e_rules": include_e_rules,
            "target_prefix": "file:///E:/DRIVE",
            "target_include": 0,
            "rollback_include": 1,
            "reason": "Stop SearchIndexer.exe from thrashing HDD E: (WDC WD10EZEX) in parallel with OneDrive at boot.",
        }
    )

    # 4) Admin-only Action B: Non-essential Windows Services Auto (2) -> Manual (3)
    target_svcs_observed = baseline.get("non_ms_auto_services", {}).get("target_services", {})
    for target in TARGET_AUTO_TO_MANUAL_SERVICES:
        svc_name = target["name"]
        if svc_name.lower() in PROTECTED_SERVICES:
            continue
        obs = target_svcs_observed.get(svc_name)
        current_start = obs.get("start") if isinstance(obs, dict) else None
        if obs is None or current_start == 2:
            admin_actions.append(
                {
                    "id": f"service_manual_{svc_name}",
                    "kind": "windows_service_start_mode",
                    "service_name": svc_name,
                    "observed_start": current_start,
                    "target_start": 3,  # Manual
                    "rollback_start": current_start if current_start is not None else 2,
                    "reason": target["reason"],
                }
            )

    # 5) Admin-only Action C: Duplicate / Logon Storm Scheduled Tasks
    matched_tasks = baseline.get("scheduled_tasks", {}).get("matched_duplicate_targets", [])
    admin_actions.append(
        {
            "id": "disable_duplicate_logon_tasks",
            "kind": "scheduled_tasks_disable",
            "observed_tasks": matched_tasks,
            "target_patterns": [t["pattern"] for t in TARGET_DUPLICATE_LOGON_TASKS],
            "reason": "Eliminate logon tasks bypassing StartupApproved (BkavCA JVM, certreg, duplicate OneDrive, stale GoogleUpdater).",
        }
    )

    return {
        "safe_user_actions": safe_actions,
        "admin_only_actions": admin_actions,
    }


def render_elevated_powershell_scripts(plan: dict[str, Any]) -> tuple[str, str]:
    """Generate deterministic elevated PowerShell apply & rollback scripts for Admin-only changes."""
    admin_actions = plan.get("admin_only_actions", [])
    service_actions = [a for a in admin_actions if a["kind"] == "windows_service_start_mode"]
    svc_names = [a["service_name"] for a in service_actions]
    task_patterns = [t["pattern"] for t in TARGET_DUPLICATE_LOGON_TASKS]

    svc_array_ps = ", ".join(f"'{name}'" for name in svc_names) if svc_names else ""
    task_array_ps = ", ".join(f"'{pat}'" for pat in task_patterns)

    apply_lines = [
        "#Requires -RunAsAdministrator",
        "# CHIMERA-ONE Phase-0 Elevated Workstation Triage (Generated by chimera_host_triage.py)",
        "# Review carefully before executing in an elevated PowerShell prompt.",
        "$ErrorActionPreference = 'Stop'",
        "",
        "# 1. Disable Windows SearchIndexer crawling on HDD E:\\DRIVE (Include = 0)",
        "$csmRoot = 'HKLM:\\SOFTWARE\\Microsoft\\Windows Search\\CrawlScopeManager\\Windows\\SystemIndex\\WorkingSetRules'",
        "if (Test-Path $csmRoot) {",
        "    Get-ChildItem $csmRoot | ForEach-Object {",
        "        $props = Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue",
        "        if ($props.URL -and ($props.URL -like '*file:///E:*DRIVE*' -or $props.URL -like '*E:/*DRIVE*' -or $props.URL -like '*E:\\*DRIVE*') -and $props.Include -eq 1) {",
        "            Write-Host \"[SearchIndexer] Setting Include=0 for $($props.URL)\"",
        "            Set-ItemProperty -Path $_.PSPath -Name Include -Value 0 -Type DWord",
        "        }",
        "    }",
        "    Restart-Service WSearch -Force -ErrorAction SilentlyContinue",
        "}",
        "",
        "# 2. Switch non-essential T+0s Auto Windows Services to Manual (Protected services untouched)",
        f"$targetServices = @({svc_array_ps})",
        "foreach ($svcName in $targetServices) {",
        "    $svc = Get-Service -Name $svcName -ErrorAction SilentlyContinue",
        "    if ($null -ne $svc) {",
        "        Write-Host \"[Service] Setting $svcName -> Manual\"",
        "        Set-Service -Name $svcName -StartupType Manual",
        "    }",
        "}",
        "",
        "# 3. Disable duplicate/bypass Logon Scheduled Tasks",
        f"$taskPatterns = @({task_array_ps})",
        "Get-ScheduledTask | ForEach-Object {",
        "    $t = $_",
        "    foreach ($pat in $taskPatterns) {",
        "        if ($t.TaskName -like \"*$pat*\" -and $t.State -ne 'Disabled') {",
        "            Write-Host \"[ScheduledTask] Disabling $($t.TaskPath)$($t.TaskName)\"",
        "            Disable-ScheduledTask -TaskName $t.TaskName -TaskPath $t.TaskPath | Out-Null",
        "            break",
        "        }",
        "    }",
        "}",
        "Write-Host '[CHIMERA] Elevated Phase-0 triage complete. Reboot and capture post-triage A/B baseline.'",
    ]

    rollback_lines = [
        "#Requires -RunAsAdministrator",
        "# CHIMERA-ONE Phase-0 Elevated Rollback Script (Generated by chimera_host_triage.py)",
        "$ErrorActionPreference = 'Stop'",
        "",
        "# 1. Restore Windows SearchIndexer E:\\DRIVE rules back to Include = 1",
        "$csmRoot = 'HKLM:\\SOFTWARE\\Microsoft\\Windows Search\\CrawlScopeManager\\Windows\\SystemIndex\\WorkingSetRules'",
        "if (Test-Path $csmRoot) {",
        "    Get-ChildItem $csmRoot | ForEach-Object {",
        "        $props = Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue",
        "        if ($props.URL -and ($props.URL -like '*file:///E:*DRIVE*' -or $props.URL -like '*E:/*DRIVE*' -or $props.URL -like '*E:\\*DRIVE*') -and $props.Include -eq 0) {",
        "            Write-Host \"[Rollback SearchIndexer] Restoring Include=1 for $($props.URL)\"",
        "            Set-ItemProperty -Path $_.PSPath -Name Include -Value 1 -Type DWord",
        "        }",
        "    }",
        "    Restart-Service WSearch -Force -ErrorAction SilentlyContinue",
        "}",
        "",
        "# 2. Restore Windows Services back to Automatic",
        f"$targetServices = @({svc_array_ps})",
        "foreach ($svcName in $targetServices) {",
        "    $svc = Get-Service -Name $svcName -ErrorAction SilentlyContinue",
        "    if ($null -ne $svc) {",
        "        Write-Host \"[Rollback Service] Restoring $svcName -> Automatic\"",
        "        Set-Service -Name $svcName -StartupType Automatic",
        "    }",
        "}",
        "",
        "# 3. Re-enable Logon Scheduled Tasks",
        f"$taskPatterns = @({task_array_ps})",
        "Get-ScheduledTask | ForEach-Object {",
        "    $t = $_",
        "    foreach ($pat in $taskPatterns) {",
        "        if ($t.TaskName -like \"*$pat*\" -and $t.State -eq 'Disabled') {",
        "            Write-Host \"[Rollback ScheduledTask] Re-enabling $($t.TaskPath)$($t.TaskName)\"",
        "            Enable-ScheduledTask -TaskName $t.TaskName -TaskPath $t.TaskPath | Out-Null",
        "            break",
        "        }",
        "    }",
        "}",
        "Write-Host '[CHIMERA] Elevated rollback complete.'",
    ]

    return "\n".join(apply_lines) + "\n", "\n".join(rollback_lines) + "\n"


# ---------------------------------------------------------------------------
# Manifest Creation, Safe Apply, and Atomic Rollback Engine
# ---------------------------------------------------------------------------


def write_rollback_manifest(
    *,
    backup_dir: Path,
    mode: str,
    baseline: dict[str, Any],
    plan: dict[str, Any],
    applied_records: list[dict[str, Any]],
    elevated_apply_ps1: str,
    elevated_rollback_ps1: str,
    target_path: Path | None = None,
) -> dict[str, Any]:
    """Write an atomic SHA-256-sealed rollback manifest under backup_dir (with safe fallback)."""
    stamp = _utc_stamp()
    filename = f"host_triage_backup_{stamp}.json"
    body: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "created_at_utc": _utc_now_iso(),
        "mode": mode,
        "baseline": baseline,
        "safe_user_actions_planned": plan.get("safe_user_actions", []),
        "safe_user_actions_applied": applied_records,
        "admin_only_actions": plan.get("admin_only_actions", []),
        "elevated_apply_ps1": elevated_apply_ps1,
        "elevated_rollback_ps1": elevated_rollback_ps1,
    }
    digest = _sha256_json(body)
    payload = dict(body)
    payload["manifest_sha256"] = digest

    target = target_path if target_path is not None else (backup_dir / filename)
    fallback_used = False
    fallback_reason = None
    try:
        written = _atomic_write_json(target, payload)
    except PermissionError as exc:
        fallback_used = True
        fallback_reason = str(exc)
        fb_dir = Path(tempfile.gettempdir()) / "chimera_triage_backups"
        written = _atomic_write_json(fb_dir / filename, payload)

    return {
        "manifest_path": str(written),
        "requested_backup_dir": str(backup_dir),
        "fallback_used": fallback_used,
        "fallback_reason": fallback_reason,
        "manifest_sha256": digest,
    }


def apply_safe_actions(
    plan: dict[str, Any],
    *,
    registry_store: StartupApprovedStore | None = None,
) -> list[dict[str, Any]]:
    """Execute ONLY reversible user-level safe actions and return rollback records."""
    store = registry_store or WinRegStartupApprovedStore()
    applied: list[dict[str, Any]] = []

    for action in plan.get("safe_user_actions", []):
        kind = action.get("kind")
        if kind == "antigravity_ignore":
            path = Path(action["path"])
            existed = path.exists()
            prev_text = path.read_text(encoding="utf-8") if existed else None
            missing = list(action.get("missing_rules", []))
            if missing:
                new_text = (prev_text or "# CHIMERA-TP .antigravityignore\n").rstrip("\n") + "\n"
                for rule in missing:
                    new_text += f"{rule}\n"
                path.write_text(new_text, encoding="utf-8", newline="\n")
                applied.append(
                    {
                        "id": action["id"],
                        "kind": kind,
                        "path": str(path),
                        "previous_existed": existed,
                        "previous_content": prev_text,
                        "added_rules": missing,
                        "applied": True,
                    }
                )
        elif kind == "hkcu_startup_approved_disable":
            hive = str(action["hive"])
            subkey = str(action["subkey"])
            value_name = str(action["value_name"])
            current = store.read_binary(hive, subkey, value_name)
            if current is None:
                applied.append(
                    {
                        "id": action["id"],
                        "kind": kind,
                        "applied": False,
                        "reason": "value_not_found_or_unreadable",
                    }
                )
                continue
            disabled_bytes = make_disabled_startup_approved_bytes()
            store.write_binary(hive, subkey, value_name, disabled_bytes)
            applied.append(
                {
                    "id": action["id"],
                    "kind": kind,
                    "hive": hive,
                    "subkey": subkey,
                    "value_name": value_name,
                    "previous_raw_hex": current.hex(),
                    "new_raw_hex": disabled_bytes.hex(),
                    "applied": True,
                }
            )
    return applied


def rollback_from_manifest(
    manifest_path: str | Path,
    *,
    registry_store: StartupApprovedStore | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Validate a rollback manifest's SHA-256 seal and restore all recorded safe actions."""
    mpath = Path(manifest_path)
    if not mpath.exists():
        raise FileNotFoundError(f"Rollback manifest not found: {mpath}")
    data = json.loads(mpath.read_text(encoding="utf-8"))
    recorded_sha = data.get("manifest_sha256")
    if not recorded_sha:
        raise ValueError("Rollback manifest is missing manifest_sha256 integrity seal")
    body = {k: v for k, v in data.items() if k != "manifest_sha256"}
    computed_sha = _sha256_json(body)
    if computed_sha != recorded_sha:
        raise ValueError(
            f"Rollback manifest integrity check failed: expected {recorded_sha}, computed {computed_sha}"
        )

    store = registry_store or WinRegStartupApprovedStore()
    restored: list[dict[str, Any]] = []
    for rec in reversed(data.get("safe_user_actions_applied", [])):
        if not rec.get("applied"):
            continue
        kind = rec.get("kind")
        if kind == "antigravity_ignore":
            target = Path(rec["path"])
            if not dry_run:
                if rec.get("previous_existed"):
                    target.write_text(str(rec.get("previous_content") or ""), encoding="utf-8", newline="\n")
                elif target.exists():
                    target.unlink()
            restored.append({"id": rec["id"], "kind": kind, "path": str(target), "restored": not dry_run})
        elif kind == "hkcu_startup_approved_disable":
            prev_bytes = bytes.fromhex(str(rec["previous_raw_hex"]))
            if not dry_run:
                store.write_binary(str(rec["hive"]), str(rec["subkey"]), str(rec["value_name"]), prev_bytes)
            restored.append(
                {
                    "id": rec["id"],
                    "kind": kind,
                    "value_name": rec["value_name"],
                    "restored_raw_hex": prev_bytes.hex(),
                    "restored": not dry_run,
                }
            )

    return {
        "ok": True,
        "manifest_path": str(mpath),
        "manifest_sha256": recorded_sha,
        "dry_run": dry_run,
        "restored_count": len(restored),
        "restored": restored,
        "elevated_rollback_ps1": data.get("elevated_rollback_ps1", ""),
    }


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------


def _format_human_summary(report: dict[str, Any]) -> str:
    b = report["baseline"]
    cm = b["cpu_and_memory"]
    procs = b["processes"]
    svcs = b["non_ms_auto_services"]
    sa = b["startup_approved"]
    plan = report["plan"]
    manifest_meta = report["manifest"]

    lines = [
        "=== CHIMERA-ONE Host Triage Report ===",
        f"Mode:             {report['mode']} (auto_os_mutation=False)",
        f"Host / Admin:     {b['hostname']} ({b['platform']}, admin={b['is_admin']})",
        f"CPU / DiskQueue:  cpu={cm['cpu_pct']}% (measured={cm['cpu_measured']}) | disk_queue={cm['disk_queue']} ({cm['disk_queue_source']}) | avail_ram={cm['avail_ram_gib']} GiB",
        f"Processes:        total={procs['total_processes']} | chromium={procs['chromium_total']} ({procs.get('visibility_note', 'n/a')})",
        f"StartupApproved:  enabled={sa['enabled_count']} | disabled={sa['disabled_count']}",
        f"Auto Services:    win32_auto={svcs['total_auto_win32_services']} | non_ms_auto={len(svcs['non_ms_auto_services'])} | target_hits={len(svcs['target_services'])}",
        f"SearchIndexer E:: measured={b['search_indexer_e_rules']['measured']} | rules={len(b['search_indexer_e_rules']['e_drive_rules'])} | access_denied={b['search_indexer_e_rules']['access_denied']}",
        f".antigravityignore: compliant={b['antigravity_ignore']['compliant']} (missing={b['antigravity_ignore']['missing_rules']})",
        f"Rollback Manifest: {manifest_meta['manifest_path']} (sha256={manifest_meta['manifest_sha256'][:16]}...)",
        "",
        f"Safe User Actions Planned ({len(plan['safe_user_actions'])}):",
    ]
    if not plan["safe_user_actions"]:
        lines.append("  (none - all safe user-level checks already clean)")
    else:
        for act in plan["safe_user_actions"]:
            lines.append(f"  - [{act['kind']}] {act['id']}: {act['reason']}")

    lines.append("")
    lines.append(f"Admin-Only Actions ({len(plan['admin_only_actions'])}) — NOT mutated silently; run elevated PowerShell below:")
    for act in plan["admin_only_actions"]:
        lines.append(f"  - [{act['kind']}] {act['id']}: {act['reason']}")

    lines.append("")
    lines.append("--- Elevated PowerShell Apply Script (Admin-Only Changes) ---")
    lines.append(report["elevated_apply_ps1"].rstrip())
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="CHIMERA-ONE reversible Windows workstation triage CLI (dry-run by default)."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Capture live A/B baseline, write rollback manifest, and print safe + elevated PS1 plan (default).",
    )
    mode.add_argument(
        "--apply-safe",
        action="store_true",
        help="Apply ONLY reversible user-level safe actions after writing an atomic rollback manifest.",
    )
    mode.add_argument(
        "--rollback",
        metavar="MANIFEST",
        help="Restore reversible user-level actions from a previously saved rollback manifest.",
    )
    parser.add_argument(
        "--backup-dir",
        default=str(Path.home() / ".chimera"),
        help="Directory for atomic host_triage_backup_<ts>.json manifests (default: ~/.chimera).",
    )
    parser.add_argument(
        "--repo-root",
        default=str(_REPO_ROOT),
        help="Repository root for .antigravityignore inspection.",
    )
    parser.add_argument(
        "--baseline-out",
        default=None,
        help="Optional path to write standalone A/B baseline JSON.",
    )
    parser.add_argument(
        "--ps1-out",
        default=None,
        help="Optional path to write elevated PowerShell apply script (.ps1).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit full structured JSON report to stdout.",
    )
    parser.add_argument(
        "--skip-schtasks",
        action="store_true",
        help="Skip optional schtasks.exe CSV fallback when TaskCache registry is restricted.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.rollback:
        res = rollback_from_manifest(args.rollback)
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=True))
        else:
            print(
                f"[CHIMERA Rollback] Verified {res['manifest_path']} "
                f"(sha256={res['manifest_sha256'][:16]}...), restored {res['restored_count']} safe action(s)."
            )
            if res.get("elevated_rollback_ps1"):
                print("\n--- Elevated PowerShell Rollback Script (Admin-Only Changes) ---")
                print(res["elevated_rollback_ps1"].rstrip())
        return 0

    mode = "apply_safe" if args.apply_safe else "dry_run"
    repo_root = Path(args.repo_root).resolve()
    backup_dir = Path(args.backup_dir)

    baseline = capture_baseline(
        repo_root=repo_root,
        allow_schtasks_fallback=not args.skip_schtasks,
    )
    plan = build_triage_plan(baseline, repo_root=repo_root)
    apply_ps1, rollback_ps1 = render_elevated_powershell_scripts(plan)

    # Always persist pre-mutation backup manifest atomically BEFORE applying any safe change.
    applied_records: list[dict[str, Any]] = []
    manifest_meta = write_rollback_manifest(
        backup_dir=backup_dir,
        mode=mode,
        baseline=baseline,
        plan=plan,
        applied_records=applied_records,
        elevated_apply_ps1=apply_ps1,
        elevated_rollback_ps1=rollback_ps1,
    )

    if mode == "apply_safe":
        applied_records = apply_safe_actions(plan)
        manifest_meta = write_rollback_manifest(
            backup_dir=backup_dir,
            mode=mode,
            baseline=baseline,
            plan=plan,
            applied_records=applied_records,
            elevated_apply_ps1=apply_ps1,
            elevated_rollback_ps1=rollback_ps1,
            target_path=Path(manifest_meta["manifest_path"]),
        )

    if args.baseline_out:
        _atomic_write_json(Path(args.baseline_out), baseline)
    if args.ps1_out:
        ps1_path = Path(args.ps1_out)
        ps1_path.parent.mkdir(parents=True, exist_ok=True)
        ps1_path.write_text(apply_ps1, encoding="utf-8", newline="\n")

    report = {
        "ok": True,
        "mode": mode,
        "baseline": baseline,
        "plan": plan,
        "applied_records": applied_records,
        "manifest": manifest_meta,
        "elevated_apply_ps1": apply_ps1,
        "elevated_rollback_ps1": rollback_ps1,
    }

    if args.json:
        # JSON on stdout must also work with legacy Windows pipe encodings.
        print(json.dumps(report, indent=2, ensure_ascii=True))
    else:
        print(_format_human_summary(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
