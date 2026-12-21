"""CHIMERA S9 — SSD-Immortality Shield (Zero-Spawn Process-IO Watchdog, Task-Log Guillotine & Wear Mirage).

Eliminates O(N^2) SSD write amplification on constrained endurance drives (e.g., PNY CS900 240GB ~80 TBW)
caused by Antigravity 1-second full-file task-*.log rewrites and Electron/Chromium cache churn:

1. `ProcessIoWatchdog`: pure Win32 ctypes `GetProcessIoCounters` (Windows) or `/proc/<pid>/io` (Linux),
   zero subprocess spawns, `< 10 ms` per poll, computes live `MB/min` & `GB/hr` write velocity and
   `GREEN` / `AMBER` / `RED` wear posture.
2. `TaskLogGuillotine`: `< 1 ms` `os.stat` fuse on `~/.gemini/antigravity/brain/*/.system_generated/tasks/task-*.log`.
   Snapshots lossless head (`2 KB`) + tail (`4 KB`) + error lines before truncating runaway logs (`>= 5 MiB`),
   preventing O(N^2) rewrite escalation. Gracefully surfaces locked-file alerts without crashing.
3. `SsdWearMirage`: audits and atomically redirects unlocked high-churn cache directories (Antigravity,
   browser_recordings, inactive Chrome profiles) onto `F:\\ChimeraWearSink\\` (HDD, infinite write endurance)
   via unprivileged NTFS Junctions (`mklink /J`) with atomic rename-first lock probing and rollback manifest.
4. `detect_long_running_daemon_cmd`: `< 0.05 ms` PreToolUse classifier identifying noisy daemon/watch
   commands that should be wrapped by `scripts/chimera_ring_tee.py` so `task-*.log` stays `< 64 KB`.

CHIMERA-ONE Invariants:
- Lazy-loaded: `0 B` boot RSS when unused (Law 7 `< 80 MiB`).
- Law 2 Zero-Choke: zero `EmptyWorkingSet`, zero `SuspendProcess`, zero shell spawns in hot paths.
- Law 6 Safety: rename-first lock test + parity check + lossless snapshots + rollback manifest.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

# Process prefixes / names tracked for SSD write amplification telemetry.
_TRACKED_PROC_FAMILIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("antigravity", ("antigravity.exe", "antigravity")),
    ("language_server", ("language_server.exe", "language_server_windows_x64.exe", "language_server")),
    ("chrome", ("chrome.exe", "chromium", "chromium-browser")),
    ("webview2", ("msedgewebview2.exe",)),
    ("node", ("node.exe", "node")),
    ("codex", ("codex.exe", "codex-windows-sandbox-service.exe", "codex")),
    ("chimera_python", ("pythonw.exe", "python.exe", "python3")),
)

_DAEMON_NOISY_CMD_RE = re.compile(
    r"(?i)("
    r"\btail\s+-f\b|"
    r"\bget-content\b[^|\r\n]*-wait\b|"
    r"\bping\s+-t\b|"
    r"\bwatch\s+-n\b|"
    r"\bdocker\s+logs\s+-f\b|"
    r"\bjournalctl\s+-f\b|"
    r"\bnpm\s+run\s+(?:dev|watch|start)\b|"
    r"\bpnpm\s+(?:dev|watch)\b|"
    r"\byarn\s+(?:dev|watch)\b|"
    r"\bvite\b(?:\s|$)|"
    r"\buvicorn\b[^|\r\n]*--reload\b|"
    r"\bwhile\s*\(\s*\$true\s*\)|"
    r"\bwhile\s+true\s*;\s*do\b|"
    r"\bpytest\b[^|\r\n]*(?:-f|--looponfail)\b"
    r")"
)

_SIGNAL_LINE_RE = re.compile(
    r"(?i)\b(?:error|fatal|fail(?:ed|ure)?|traceback|exception|critical|panic|assertionerror|syntaxerror|errno)\b"
)


def _match_family(proc_name: str) -> str | None:
    low = proc_name.strip().lower()
    if not low:
        return None
    for fam, patterns in _TRACKED_PROC_FAMILIES:
        for pat in patterns:
            if low == pat or low.startswith(pat.rstrip(".exe") + "_"):
                return fam
    if low.startswith("language_server"):
        return "language_server"
    return None


def is_junction_or_symlink(path: Path) -> bool:
    """Return True if path is an NTFS junction, directory symlink, or POSIX symlink."""
    try:
        if path.is_symlink():
            return True
        st = os.lstat(str(path))
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & 0x0400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return False


def _read_junction_target(path: Path) -> str | None:
    try:
        return os.readlink(str(path))
    except OSError:
        return None


def _sample_process_io_win32() -> dict[str, dict[str, Any]]:
    import ctypes
    import ctypes.wintypes as w

    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", w.DWORD),
            ("cntUsage", w.DWORD),
            ("th32ProcessID", w.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", w.DWORD),
            ("cntThreads", w.DWORD),
            ("th32ParentProcessID", w.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", w.DWORD),
            ("szExeFile", w.WCHAR * 260),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    # The pointer types below belong to this invocation. Setting argtypes
    # on ctypes.windll would also change the ABI used by concurrent readers.
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = w.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    k32.Process32FirstW.restype = w.BOOL
    k32.Process32FirstW.argtypes = [w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.restype = w.BOOL
    k32.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.OpenProcess.restype = w.HANDLE
    k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    k32.GetProcessIoCounters.restype = w.BOOL
    k32.GetProcessIoCounters.argtypes = [w.HANDLE, ctypes.POINTER(IO_COUNTERS)]
    k32.CloseHandle.argtypes = [w.HANDLE]

    agg: dict[str, dict[str, Any]] = {}
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == w.HANDLE(-1).value:
        return agg
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(pe)
        if k32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                exe = pe.szExeFile
                fam = _match_family(exe)
                if fam is not None:
                    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pe.th32ProcessID)
                    if h:
                        try:
                            io = IO_COUNTERS()
                            if k32.GetProcessIoCounters(h, ctypes.byref(io)):
                                rec = agg.setdefault(
                                    fam,
                                    {
                                        "procs": 0,
                                        "write_bytes": 0,
                                        "read_bytes": 0,
                                        "write_ops": 0,
                                        "exe_names": set(),
                                    },
                                )
                                rec["procs"] += 1
                                rec["write_bytes"] += int(io.WriteTransferCount)
                                rec["read_bytes"] += int(io.ReadTransferCount)
                                rec["write_ops"] += int(io.WriteOperationCount)
                                rec["exe_names"].add(exe)
                        finally:
                            k32.CloseHandle(h)
                if not k32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        k32.CloseHandle(snap)

    for rec in agg.values():
        rec["exe_names"] = sorted(rec["exe_names"])
        rec["write_mb"] = round(rec["write_bytes"] / 1048576.0, 2)
        rec["read_mb"] = round(rec["read_bytes"] / 1048576.0, 2)
    return agg


def _sample_process_io_linux() -> dict[str, dict[str, Any]]:
    agg: dict[str, dict[str, Any]] = {}
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return agg
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            comm = (entry / "comm").read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            continue
        fam = _match_family(comm)
        if fam is None:
            continue
        try:
            io_txt = (entry / "io").read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        wb = rb = wops = 0
        for line in io_txt.splitlines():
            if line.startswith("write_bytes:"):
                wb = int(line.split(":", 1)[1].strip())
            elif line.startswith("read_bytes:"):
                rb = int(line.split(":", 1)[1].strip())
            elif line.startswith("syscw:"):
                wops = int(line.split(":", 1)[1].strip())
        rec = agg.setdefault(
            fam,
            {"procs": 0, "write_bytes": 0, "read_bytes": 0, "write_ops": 0, "exe_names": set()},
        )
        rec["procs"] += 1
        rec["write_bytes"] += wb
        rec["read_bytes"] += rb
        rec["write_ops"] += wops
        rec["exe_names"].add(comm)
    for rec in agg.values():
        rec["exe_names"] = sorted(rec["exe_names"])
        rec["write_mb"] = round(rec["write_bytes"] / 1048576.0, 2)
        rec["read_mb"] = round(rec["read_bytes"] / 1048576.0, 2)
    return agg


def sample_process_io() -> dict[str, Any]:
    """Zero-spawn live process I/O snapshot across Windows ctypes or Linux /proc."""
    t0 = time.perf_counter()
    if sys.platform == "win32":
        families = _sample_process_io_win32()
        backend = "win32_GetProcessIoCounters"
    else:
        families = _sample_process_io_linux()
        backend = "linux_proc_io"
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return {
        "ts": time.time(),
        "backend": backend,
        "elapsed_ms": elapsed_ms,
        "families": families,
    }


class ProcessIoWatchdog:
    """Rolling-window process write velocity tracker with SSD endurance posture."""

    def __init__(
        self,
        *,
        amber_gb_per_hr: float = 1.0,
        red_gb_per_hr: float = 2.0,
        ssd_tbw_rating: float = 80.0,
        write_amplification_factor: float = 2.5,
        max_samples: int = 30,
    ) -> None:
        self.amber_gb_per_hr = float(amber_gb_per_hr)
        self.red_gb_per_hr = float(red_gb_per_hr)
        self.ssd_tbw_rating = float(ssd_tbw_rating)
        self.write_amplification_factor = float(write_amplification_factor)
        self._samples: deque[dict[str, Any]] = deque(maxlen=max(4, int(max_samples)))
        self._lock = threading.Lock()

    def poll(self, sample_override: dict[str, Any] | None = None) -> dict[str, Any]:
        snap = sample_override if sample_override is not None else sample_process_io()
        with self._lock:
            prev = self._samples[0] if self._samples else None
            self._samples.append(snap)
            sample_count = len(self._samples)

        fams = snap.get("families") or {}
        agy_mb = float((fams.get("antigravity") or {}).get("write_mb", 0.0))
        ls_mb = float((fams.get("language_server") or {}).get("write_mb", 0.0))
        chrome_mb = float((fams.get("chrome") or {}).get("write_mb", 0.0))
        webview_mb = float((fams.get("webview2") or {}).get("write_mb", 0.0))
        chimera_mb = float((fams.get("chimera_python") or {}).get("write_mb", 0.0))
        total_non_chimera_mb = round(
            sum(
                float(v.get("write_mb", 0.0))
                for k, v in fams.items()
                if k != "chimera_python"
            ),
            2,
        )
        efficiency_ratio = round((agy_mb + ls_mb) / max(chimera_mb, 0.01), 1)

        rates_gb_hr: dict[str, float] = {}
        total_rate_gb_hr = 0.0
        dt_s = 0.0
        if prev is not None:
            dt_s = float(snap.get("ts", 0.0)) - float(prev.get("ts", 0.0))
            if dt_s >= 1.5:
                prev_fams = prev.get("families") or {}
                for k, v in fams.items():
                    pb = int((prev_fams.get(k) or {}).get("write_bytes", 0))
                    cb = int(v.get("write_bytes", 0))
                    delta_b = max(0, cb - pb)
                    gb_hr = round((delta_b / (1024.0 ** 3)) * (3600.0 / dt_s), 4)
                    rates_gb_hr[k] = gb_hr
                    if k != "chimera_python":
                        total_rate_gb_hr += gb_hr
                total_rate_gb_hr = round(total_rate_gb_hr, 4)

        posture = "GREEN"
        if total_rate_gb_hr >= self.red_gb_per_hr:
            posture = "RED"
        elif total_rate_gb_hr >= self.amber_gb_per_hr:
            posture = "AMBER"

        # Estimate monthly NAND TBW % at 8 active hours/day under observed rate.
        est_nand_tb_month = round(
            (total_rate_gb_hr * 8.0 * 30.0 * self.write_amplification_factor) / 1024.0,
            3,
        )
        tbw_pct_month = round((est_nand_tb_month / max(self.ssd_tbw_rating, 1.0)) * 100.0, 2)

        return {
            "ok": True,
            "backend": snap.get("backend"),
            "sample_elapsed_ms": snap.get("elapsed_ms"),
            "sample_count": sample_count,
            "window_s": round(dt_s, 2),
            "posture": posture,
            "thresholds_gb_hr": {"amber": self.amber_gb_per_hr, "red": self.red_gb_per_hr},
            "write_rate_gb_per_hr": total_rate_gb_hr,
            "family_rates_gb_per_hr": rates_gb_hr,
            "cumulative_mb": {
                "antigravity": agy_mb,
                "language_server": ls_mb,
                "chrome": chrome_mb,
                "webview2": webview_mb,
                "chimera_python": chimera_mb,
                "total_non_chimera": total_non_chimera_mb,
            },
            "efficiency_ratio_vs_agy": efficiency_ratio,
            "ssd_wear_projection": {
                "rated_tbw": self.ssd_tbw_rating,
                "assumed_waf": self.write_amplification_factor,
                "est_nand_tb_per_month_8h_day": est_nand_tb_month,
                "est_tbw_pct_per_month": tbw_pct_month,
            },
            "families": fams,
        }


class TaskLogGuillotine:
    """5 MiB hard fuse against Antigravity's O(N^2) 1-second full-file task-*.log rewrite bug."""

    def __init__(
        self,
        *,
        brain_root: Path | None = None,
        snapshot_dir: Path | None = None,
        max_log_bytes: int | None = None,
        head_bytes: int = 2048,
        tail_bytes: int = 4096,
    ) -> None:
        self.brain_root = brain_root or (Path.home() / ".gemini" / "antigravity" / "brain")
        self.snapshot_dir = snapshot_dir or (Path.home() / ".chimera" / "task_log_snapshots")
        if max_log_bytes is None:
            env_mb = float(os.environ.get("CHIMERA_TASK_LOG_MAX_MB", "5.0") or "5.0")
            max_log_bytes = max(65536, int(env_mb * 1024 * 1024))
        self.max_log_bytes = int(max_log_bytes)
        self.head_bytes = int(head_bytes)
        self.tail_bytes = int(tail_bytes)
        self._lock = threading.Lock()
        self._last_scan_ts = 0.0
        self._stats = {
            "scans": 0,
            "truncated_count": 0,
            "bytes_saved": 0,
            "locked_alerts": 0,
            "last_actions": [],
        }

    def _snapshot_and_truncate(self, log_path: Path, size_bytes: int) -> dict[str, Any]:
        cid = log_path.parent.parent.parent.name
        ts_tag = time.strftime("%Y%m%d_%H%M%S")
        snap_name = f"{cid[:16]}__{log_path.stem}__{ts_tag}.txt"
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        snap_path = self.snapshot_dir / snap_name

        # Read lossless head + tail + tail error signals without loading multi-GB file into RAM.
        with open(log_path, "rb") as rf:
            head_raw = rf.read(self.head_bytes)
            err_window_size = min(size_bytes, 65536)
            rf.seek(max(0, size_bytes - err_window_size))
            tail_window = rf.read(err_window_size)
            tail_raw = tail_window[-self.tail_bytes:] if len(tail_window) > self.tail_bytes else tail_window

        signal_lines: list[str] = []
        seen_sig: set[str] = set()
        for line in tail_window.decode("utf-8", errors="replace").splitlines():
            if _SIGNAL_LINE_RE.search(line):
                trimmed = line.strip()[:220]
                if trimmed and trimmed not in seen_sig:
                    seen_sig.add(trimmed)
                    signal_lines.append(trimmed)
                    if len(signal_lines) >= 20:
                        break

        head_txt = head_raw.decode("utf-8", errors="replace")
        tail_txt = tail_raw.decode("utf-8", errors="replace")
        sig_block = ("\n".join(signal_lines) + "\n") if signal_lines else "(none)\n"

        compact_body = (
            f"=== [CHIMERA SSD-GUILLOTINE] Runaway task log capped ===\n"
            f"original_bytes={size_bytes} threshold_bytes={self.max_log_bytes} ts={ts_tag}\n"
            f"snapshot={snap_path}\n"
            f"--- HEAD ({len(head_raw)}B) ---\n{head_txt}\n"
            f"--- SIGNAL ERRORS ({len(signal_lines)}) ---\n{sig_block}"
            f"--- TAIL ({len(tail_raw)}B) ---\n{tail_txt}\n"
        )
        snap_path.write_text(compact_body, encoding="utf-8", errors="replace")

        compact_bytes = compact_body.encode("utf-8", errors="replace")
        try:
            with open(log_path, "r+b") as wf:
                wf.seek(0)
                wf.write(compact_bytes)
                wf.truncate()
            saved = max(0, size_bytes - len(compact_bytes))
            return {
                "path": str(log_path),
                "cid": cid,
                "action": "truncated",
                "before_bytes": size_bytes,
                "after_bytes": len(compact_bytes),
                "saved_bytes": saved,
                "snapshot": str(snap_path),
                "locked_alert": False,
            }
        except OSError as exc:
            return {
                "path": str(log_path),
                "cid": cid,
                "action": "locked_alert",
                "before_bytes": size_bytes,
                "after_bytes": size_bytes,
                "saved_bytes": 0,
                "snapshot": str(snap_path),
                "locked_alert": True,
                "error": str(exc)[:160],
            }

    def scan(self, *, apply: bool = True) -> dict[str, Any]:
        """Scan all Antigravity task-*.log files (`os.stat`, `< 1 ms`) and guillotine any >= threshold."""
        t0 = time.perf_counter()
        scanned = 0
        max_bytes = 0
        max_path = ""
        offenders: list[dict[str, Any]] = []
        actions: list[dict[str, Any]] = []
        locked_alerts: list[dict[str, Any]] = []

        if self.brain_root.is_dir():
            for log_path in self.brain_root.glob("*/.system_generated/tasks/task-*.log"):
                try:
                    sz = log_path.stat().st_size
                except OSError:
                    continue
                scanned += 1
                if sz > max_bytes:
                    max_bytes = sz
                    max_path = str(log_path)
                if sz >= self.max_log_bytes:
                    offenders.append({"path": str(log_path), "size_bytes": sz, "size_mb": round(sz / 1048576.0, 3)})
                    if apply:
                        act = self._snapshot_and_truncate(log_path, sz)
                        actions.append(act)
                        if act.get("locked_alert"):
                            locked_alerts.append(act)

        with self._lock:
            self._last_scan_ts = time.time()
            self._stats["scans"] += 1
            for a in actions:
                if a.get("action") == "truncated":
                    self._stats["truncated_count"] += 1
                    self._stats["bytes_saved"] += int(a.get("saved_bytes", 0))
                elif a.get("locked_alert"):
                    self._stats["locked_alerts"] += 1
            if actions:
                self._stats["last_actions"] = (actions + self._stats["last_actions"])[:10]
            stats_snap = dict(self._stats)

        return {
            "ok": True,
            "apply": bool(apply),
            "threshold_mb": round(self.max_log_bytes / 1048576.0, 2),
            "logs_scanned": scanned,
            "max_log_kb": round(max_bytes / 1024.0, 2),
            "max_log_path": max_path,
            "offenders_found": len(offenders),
            "offenders": offenders[:10],
            "actions": actions,
            "locked_alerts": locked_alerts,
            "cumulative": stats_snap,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    def maybe_scan(self, *, min_interval_s: float = 30.0, apply: bool = True) -> dict[str, Any] | None:
        now = time.time()
        with self._lock:
            if (now - self._last_scan_ts) < float(min_interval_s):
                return None
            self._last_scan_ts = now
        return self.scan(apply=apply)


def _dir_size_and_files(root: Path, *, max_files: int = 20000) -> tuple[int, int]:
    total = 0
    cnt = 0
    if not root.exists():
        return 0, 0
    for r, _, fns in os.walk(str(root)):
        for fn in fns:
            cnt += 1
            try:
                total += os.path.getsize(os.path.join(r, fn))
            except OSError:
                pass
            if cnt >= max_files:
                return total, cnt
    return total, cnt


def _create_windows_junction(link_path: Path, target_path: Path) -> tuple[bool, str]:
    if sys.platform != "win32":
        try:
            os.symlink(str(target_path), str(link_path), target_is_directory=True)
            return True, "symlink"
        except OSError as exc:
            return False, str(exc)
    proc = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(link_path), str(target_path)],
        capture_output=True,
        text=True,
        timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode == 0 and is_junction_or_symlink(link_path):
        return True, (proc.stdout or "").strip()
    return False, (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()


class SsdWearMirage:
    """Redirects hot Electron/Chromium/recording caches off SSD onto infinite-TBW HDD via NTFS Junctions."""

    def __init__(
        self,
        *,
        sink_root: Path | None = None,
        manifest_path: Path | None = None,
        home_dir: Path | None = None,
        appdata_dir: Path | None = None,
        localappdata_dir: Path | None = None,
    ) -> None:
        self.home_dir = home_dir or Path.home()
        self.appdata_dir = appdata_dir or Path(os.environ.get("APPDATA", str(self.home_dir / "AppData" / "Roaming")))
        self.localappdata_dir = localappdata_dir or Path(
            os.environ.get("LOCALAPPDATA", str(self.home_dir / "AppData" / "Local"))
        )
        default_sink = Path("F:/ChimeraWearSink") if (sys.platform == "win32" and Path("F:/").exists()) else (
            self.home_dir / ".chimera" / "wear_sink"
        )
        self.sink_root = sink_root or Path(os.environ.get("CHIMERA_WEAR_SINK_ROOT", str(default_sink)))
        self.manifest_path = manifest_path or (self.home_dir / ".chimera" / "ssd_wear_mirage_manifest.json")

    def discover_candidates(self, *, include_chrome: bool = True) -> list[dict[str, Any]]:
        out: list[tuple[str, str, Path]] = []
        agy_root = self.appdata_dir / "Antigravity"
        for sub in ("Partitions", "Cache", "Code Cache", "GrShaderCache", "GPUCache", "DawnWebGPUCache", "DawnGraphiteCache", "ShaderCache", "logs"):
            p = agy_root / sub
            if p.exists() or is_junction_or_symlink(p):
                out.append((f"antigravity_{sub.lower().replace(' ', '_')}", "antigravity", p))

        gem_root = self.home_dir / ".gemini" / "antigravity"
        for sub in ("browser_recordings", "code_tracker"):
            p = gem_root / sub
            if p.exists() or is_junction_or_symlink(p):
                out.append((f"gemini_{sub}", "antigravity_aux", p))

        if include_chrome:
            chrome_ud = self.localappdata_dir / "Google" / "Chrome" / "User Data"
            if chrome_ud.is_dir():
                for prof in sorted(chrome_ud.iterdir(), key=lambda x: x.name):
                    if not prof.is_dir():
                        continue
                    if prof.name == "Default" or prof.name.startswith("Profile "):
                        for sub in ("Cache", "Code Cache", "Service Worker", "GPUCache"):
                            p = prof / sub
                            if p.exists() or is_junction_or_symlink(p):
                                key = f"chrome_{prof.name.lower().replace(' ', '_')}_{sub.lower().replace(' ', '_')}"
                                out.append((key, "chrome", p))

        rows: list[dict[str, Any]] = []
        for cid, group, p in out:
            is_j = is_junction_or_symlink(p)
            target = _read_junction_target(p) if is_j else None
            sz, cnt = _dir_size_and_files(p) if not is_j else _dir_size_and_files(Path(target) if target else p)
            rows.append({
                "id": cid,
                "group": group,
                "path": str(p),
                "is_junction": is_j,
                "target": target,
                "size_bytes": sz,
                "size_mb": round(sz / 1048576.0, 2),
                "files": cnt,
            })
        rows.sort(key=lambda r: r["size_mb"], reverse=True)
        return rows

    def audit(self, *, include_chrome: bool = True) -> dict[str, Any]:
        t0 = time.perf_counter()
        cands = self.discover_candidates(include_chrome=include_chrome)
        shielded = [c for c in cands if c["is_junction"]]
        unshielded = [c for c in cands if not c["is_junction"]]
        sink_exists = self.sink_root.parent.exists() or self.sink_root.exists()
        sink_free_gb = 0.0
        if sink_exists:
            try:
                probe = self.sink_root if self.sink_root.exists() else self.sink_root.parent
                sink_free_gb = round(shutil.disk_usage(str(probe)).free / (1024.0 ** 3), 2)
            except OSError:
                pass
        return {
            "ok": True,
            "sink_root": str(self.sink_root),
            "sink_available": bool(sink_exists and sink_free_gb > 1.0),
            "sink_free_gb": sink_free_gb,
            "shielded_count": len(shielded),
            "shielded_mb": round(sum(c["size_mb"] for c in shielded), 2),
            "unshielded_count": len(unshielded),
            "unshielded_mb": round(sum(c["size_mb"] for c in unshielded), 2),
            "candidates": cands[:24],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def _load_manifest(self) -> list[dict[str, Any]]:
        if not self.manifest_path.is_file():
            return []
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save_manifest(self, rows: list[dict[str, Any]]) -> None:
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        self.manifest_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")

    def migrate_unlocked(
        self,
        *,
        ids: list[str] | None = None,
        groups: list[str] | None = None,
        min_mb: float = 0.0,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Atomically migrate unlocked cache directories to `sink_root` via NTFS Junction (rename-first lock probe)."""
        cands = self.discover_candidates(include_chrome=True)
        wanted_ids = set(ids or [])
        wanted_groups = set(groups or [])
        results: list[dict[str, Any]] = []
        migrated_mb = 0.0
        manifest = self._load_manifest()

        if not dry_run:
            self.sink_root.mkdir(parents=True, exist_ok=True)

        for c in cands:
            if c["is_junction"]:
                continue
            if wanted_ids and c["id"] not in wanted_ids:
                continue
            if wanted_groups and c["group"] not in wanted_groups:
                continue
            if float(c["size_mb"]) < float(min_mb):
                continue

            src = Path(c["path"])
            dst = self.sink_root / c["id"]
            if dry_run:
                results.append({"id": c["id"], "src": str(src), "dst": str(dst), "size_mb": c["size_mb"], "status": "would_migrate"})
                continue

            staging = src.parent / f"{src.name}.chimera_staging_{int(time.time())}"
            try:
                src.rename(staging)
            except OSError as exc:
                results.append({
                    "id": c["id"],
                    "src": str(src),
                    "dst": str(dst),
                    "size_mb": c["size_mb"],
                    "status": "skipped_locked",
                    "reason": str(exc)[:140],
                })
                continue

            try:
                if dst.exists():
                    shutil.rmtree(dst)
                shutil.copytree(staging, dst, copy_function=shutil.copy2)
                s_bytes, s_cnt = _dir_size_and_files(staging)
                d_bytes, d_cnt = _dir_size_and_files(dst)
                if d_cnt < s_cnt:
                    raise RuntimeError(f"copy_count_mismatch:{d_cnt}<{s_cnt}")
                ok_j, msg_j = _create_windows_junction(src, dst)
                if not ok_j:
                    raise RuntimeError(f"junction_failed:{msg_j}")
                shutil.rmtree(staging, ignore_errors=True)
                migrated_mb += float(c["size_mb"])
                entry = {
                    "id": c["id"],
                    "src": str(src),
                    "dst": str(dst),
                    "size_mb": c["size_mb"],
                    "files": d_cnt,
                    "bytes": d_bytes,
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                }
                manifest.append(entry)
                results.append({**entry, "status": "migrated"})
            except Exception as exc:
                # Rollback staging atomically if anything failed
                try:
                    if is_junction_or_symlink(src):
                        os.rmdir(str(src))
                    if staging.exists() and not src.exists():
                        staging.rename(src)
                except OSError:
                    pass
                results.append({
                    "id": c["id"],
                    "src": str(src),
                    "dst": str(dst),
                    "size_mb": c["size_mb"],
                    "status": "rolled_back_error",
                    "reason": str(exc)[:180],
                })

        if not dry_run:
            self._save_manifest(manifest)

        return {
            "ok": True,
            "dry_run": bool(dry_run),
            "sink_root": str(self.sink_root),
            "migrated_count": sum(1 for r in results if r["status"] == "migrated"),
            "skipped_locked_count": sum(1 for r in results if r["status"] == "skipped_locked"),
            "migrated_mb": round(migrated_mb, 2),
            "results": results,
        }


def detect_long_running_daemon_cmd(cmd: str, *, is_daemon: bool = False) -> dict[str, Any]:
    """Classify whether a shell command risks O(N^2) task-*.log bloat and suggest Ring-Tee wrapper."""
    txt = str(cmd or "").strip()
    if not txt:
        return {"risky": False}
    if "chimera_ring_tee.py" in txt:
        return {"risky": False, "already_wrapped": True}
    m = _DAEMON_NOISY_CMD_RE.search(txt)
    if not is_daemon and not m:
        return {"risky": False}
    reason = "IsDaemon=true" if is_daemon else f"matched:{m.group(1)}"
    return {
        "risky": True,
        "reason": reason,
        "advisory": (
            f"[CHIMERA SSD-SHIELD] Long-running command ({reason}) risks Antigravity 1s O(N^2) task-*.log SSD wear. "
            "Wrap stdout with `python scripts/chimera_ring_tee.py -- <cmd>` (64KB RAM ring + 100% errors) "
            "or run on svhome `/dev/shm`."
        ),
    }


def _disks_free_gb() -> dict[str, float]:
    out: dict[str, float] = {}
    if sys.platform == "win32":
        for drv in ("C", "E", "F", "V"):
            root = f"{drv}:\\"
            if os.path.exists(root):
                try:
                    out[drv] = round(shutil.disk_usage(root).free / (1024.0 ** 3), 2)
                except OSError:
                    pass
    else:
        for label, mount in (("root", "/"), ("organ_usb", "/mnt/chimera-organ"), ("shm", "/dev/shm")):
            if os.path.exists(mount):
                try:
                    out[label] = round(shutil.disk_usage(mount).free / (1024.0 ** 3), 2)
                except OSError:
                    pass
    return out


class SsdImmortalityHub:
    """Unified S9 SSD-Immortality Shield controller."""

    def __init__(self) -> None:
        self.watchdog = ProcessIoWatchdog()
        self.guillotine = TaskLogGuillotine()
        self.mirage = SsdWearMirage()

    def status(self, *, include_mirage: bool = True, apply_guillotine: bool = False) -> dict[str, Any]:
        io_res = self.watchdog.poll()
        gui_res = self.guillotine.scan(apply=apply_guillotine)
        mir_res = self.mirage.audit(include_chrome=True) if include_mirage else None

        posture = io_res["posture"]
        if gui_res["offenders_found"] > 0 or gui_res["locked_alerts"]:
            posture = "RED"

        return {
            "ok": True,
            "schema": "chimera.ssd_immortality.v1",
            "node": socket.gethostname(),
            "platform": platform.system().lower(),
            "wear_posture": posture,
            "process_io": io_res,
            "guillotine": gui_res,
            "wear_mirage": mir_res,
            "disks_free_gb": _disks_free_gb(),
        }

    def compact_deck_summary(self) -> dict[str, Any]:
        """Compact `< 700 B` telemetry slice embedded inside `/v1/autopoiesis/deck`."""
        io_res = self.watchdog.poll()
        gui_res = self.guillotine.scan(apply=False)
        posture = "RED" if (gui_res["offenders_found"] > 0 or gui_res["locked_alerts"]) else io_res["posture"]
        return {
            "wear_posture": posture,
            "write_rate_gb_per_hr": io_res["write_rate_gb_per_hr"],
            "antigravity_write_mb": io_res["cumulative_mb"]["antigravity"],
            "language_server_write_mb": io_res["cumulative_mb"]["language_server"],
            "chrome_write_mb": io_res["cumulative_mb"]["chrome"],
            "chimera_write_mb": io_res["cumulative_mb"]["chimera_python"],
            "efficiency_ratio_vs_agy": io_res["efficiency_ratio_vs_agy"],
            "task_logs_scanned": gui_res["logs_scanned"],
            "max_task_log_kb": gui_res["max_log_kb"],
            "guillotine_truncated": gui_res["cumulative"]["truncated_count"],
            "disks_free_gb": _disks_free_gb(),
        }


_GLOBAL_SSD_HUB: SsdImmortalityHub | None = None
_GLOBAL_SSD_LOCK = threading.Lock()


def get_ssd_immortality_hub() -> SsdImmortalityHub:
    global _GLOBAL_SSD_HUB
    with _GLOBAL_SSD_LOCK:
        if _GLOBAL_SSD_HUB is None:
            _GLOBAL_SSD_HUB = SsdImmortalityHub()
        return _GLOBAL_SSD_HUB
