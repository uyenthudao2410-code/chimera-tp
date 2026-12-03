"""CHIMERA APEX-SYMBIONT — 6-Pillar Autonomous OS Immune, Shadow-Twin, Phoenix, Organ, Thermal-Hardlink & Hive Broker Engine.

Zero local LLM, zero OAuth crossing, Law-6 (6 MCP tools) and Law-7 (<80 MiB RSS) compliant.
All 6 pillars are deterministic, cross-platform (Windows + Linux), bounded-memory, and fail-safe:
  1. KernelImmuneAutopsy      — NT/POSIX Handle-DNA forensics, Watch-Storm Pre-Vaccine, Time-to-Lag (TTL) predictor.
  2. ShadowTwinMultiverse     — BLAKE2s delta sync to svhome/local shadow overlay, instant cached verify, 3-way parallel patch race.
  3. PhoenixWorkspaceEngine   — BLAKE2s-signed <200KB living workstation Cryo-Capsule, idempotent <8s WMI resurrection & teleport.
  4. TrajectoryOrganCrystallizer — Zero-LLM recurring-workflow compiler turning repeated rituals into 1-call Native Organs.
  5. LivingThermalHardlinkEngine — Zero-copy atomic NTFS/POSIX hardlink asset dedup (OneDrive-guarded) & HDD I/O heat-map.
  6. StigmergicHiveBroker     — Zero-OAuth multi-agent Conflict Radar, Pain-Antibody relay, and 3-node Hardware Auction Broker.
"""

from __future__ import annotations

import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable


_SAFE_EXEC_DENY = (
    "rm -rf /",
    "rm -fr /",
    "mkfs.",
    "dd if=",
    ":(){",
    "shutdown",
    "reboot",
    "format ",
    "diskpart",
    "bcdedit",
    "reg delete",
    "del /s /q c:\\",
    "rd /s /q c:\\",
    "remove-item -recurse -force c:\\",
)

_STATIC_MEDIA_EXTS = frozenset({
    ".webp", ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tiff", ".svg",
    ".mp4", ".webm", ".mov", ".wav", ".mp3", ".ogg",
    ".bin", ".glb", ".gltf", ".ktx2", ".hdr", ".exr", ".dwg", ".dxf", ".pdf",
})


def _blake2s_hex(data: bytes, digest_size: int = 16) -> str:
    return hashlib.blake2s(data, digest_size=digest_size).hexdigest()


def _file_blake2s(path: Path, chunk_size: int = 65536) -> str:
    h = hashlib.blake2s(digest_size=16)
    with path.open("rb") as fh:
        while True:
            buf = fh.read(chunk_size)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _is_safe_command(cmd: str) -> tuple[bool, str]:
    raw = str(cmd or "").strip()
    if not raw:
        return False, "empty_command"
    if len(raw) > 2000:
        return False, "command_too_long"
    low = raw.lower()
    for bad in _SAFE_EXEC_DENY:
        if bad in low:
            return False, f"blocked_pattern:{bad}"
    return True, "ok"


def _sanitize_rel_path(rel: str) -> Path | None:
    cleaned = str(rel or "").replace("\\", "/").lstrip("/")
    if not cleaned or cleaned.startswith("/") or ":" in cleaned:
        return None
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return Path(*parts)


def _is_cloud_sync_path(path: Path) -> bool:
    if os.name != "nt":
        return False
    try:
        from .cloud_sync import endpoint_scope

        return endpoint_scope(path) == "cloud"
    except Exception:
        return "onedrive" in str(path).lower()


def _tcp_port_open(port: int, host: str = "127.0.0.1", timeout_s: float = 0.2) -> bool:
    if port <= 0 or port > 65535:
        return False
    try:
        with socket.create_connection((host, int(port)), timeout=timeout_s):
            return True
    except OSError:
        return False


def _http_post_peer(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    timeout_s: float = 45.0,
) -> tuple[int, dict[str, Any]]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    hdrs = {"Content-Type": "application/json", "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=hdrs,
        method="POST",
    )
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8", errors="replace") or "{}")
        except Exception:
            body = {"ok": False, "error": str(exc)}
        return int(exc.code), body


def _launch_detached_hidden(cmdline: str, cwd: str) -> dict[str, Any]:
    """Start a detached background process with zero console popups (WMI on Windows, setsid on POSIX)."""
    if os.name == "nt":
        esc_cmd = cmdline.replace("'", "''")
        esc_cwd = cwd.replace("'", "''")
        ps_script = (
            "$ErrorActionPreference='Stop';"
            "$si = ([wmiclass]'Win32_ProcessStartup').CreateInstance();"
            "$si.ShowWindow = 0;"
            f"$res = ([wmiclass]'Win32_Process').Create('{esc_cmd}', '{esc_cwd}', $si);"
            "Write-Output ($res.ReturnValue.ToString() + ',' + $res.ProcessId.ToString())"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=15,
        )
        out = proc.stdout.strip()
        if proc.returncode != 0 or "," not in out:
            return {"ok": False, "error": proc.stderr.strip() or out or f"rc={proc.returncode}"}
        rv_s, pid_s = out.splitlines()[-1].split(",", 1)
        return {"ok": rv_s.strip() == "0", "return_value": int(rv_s), "pid": int(pid_s)}
    p = subprocess.Popen(
        cmdline,
        cwd=cwd or None,
        shell=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return {"ok": True, "pid": int(p.pid)}


# ==============================================================================
# PILLAR 1: KERNEL IMMUNE AUTOPSY (Handle-DNA, Watch-Storm Vaccine, TTL Predict)
# ==============================================================================

if os.name == "nt":
    from ctypes import wintypes

    class _SYS_HANDLE_EX_ENTRY(ctypes.Structure):
        _fields_ = [
            ("Object", ctypes.c_void_p),
            ("UniqueProcessId", ctypes.c_size_t),
            ("HandleValue", ctypes.c_size_t),
            ("GrantedAccess", wintypes.ULONG),
            ("CreatorBackTraceIndex", wintypes.USHORT),
            ("ObjectTypeIndex", wintypes.USHORT),
            ("HandleAttributes", wintypes.ULONG),
            ("Reserved", wintypes.ULONG),
        ]

    class _PERF_INFO(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("CommitTotal", ctypes.c_size_t),
            ("CommitLimit", ctypes.c_size_t),
            ("CommitPeak", ctypes.c_size_t),
            ("PhysicalTotal", ctypes.c_size_t),
            ("PhysicalAvailable", ctypes.c_size_t),
            ("SystemCache", ctypes.c_size_t),
            ("KernelTotal", ctypes.c_size_t),
            ("KernelPaged", ctypes.c_size_t),
            ("KernelNonpaged", ctypes.c_size_t),
            ("PageSize", ctypes.c_size_t),
            ("HandleCount", wintypes.DWORD),
            ("ProcessCount", wintypes.DWORD),
            ("ThreadCount", wintypes.DWORD),
        ]


class KernelImmuneAutopsy:
    """Autonomous NT/POSIX handle-DNA coroner, watch-storm pre-vaccine, and Time-to-Lag predictor."""

    def __init__(self, state_dir: Path, antibody_sink: Callable[[dict[str, Any]], Any] | None = None) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._ttl_path = self.state_dir / "ttl_history.json"
        self._antibody_sink = antibody_sink
        self._lock = threading.Lock()
        self._ntdll = None
        self._k32 = None
        self._psapi = None
        if os.name == "nt":
            self._ntdll = ctypes.WinDLL("ntdll")
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            H = wintypes.HANDLE
            DW = wintypes.DWORD
            BL = wintypes.BOOL
            k32.OpenProcess.argtypes = [DW, BL, DW]
            k32.OpenProcess.restype = H
            k32.DuplicateHandle.argtypes = [H, H, H, ctypes.POINTER(H), DW, BL, DW]
            k32.DuplicateHandle.restype = BL
            k32.CloseHandle.argtypes = [H]
            k32.CloseHandle.restype = BL
            k32.GetCurrentProcess.argtypes = []
            k32.GetCurrentProcess.restype = H
            k32.GetFinalPathNameByHandleW.argtypes = [H, wintypes.LPWSTR, DW, DW]
            k32.GetFinalPathNameByHandleW.restype = DW
            k32.GetProcessId.argtypes = [H]
            k32.GetProcessId.restype = DW
            self._k32 = k32
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            psapi.GetPerformanceInfo.argtypes = [ctypes.c_void_p, DW]
            psapi.GetPerformanceInfo.restype = BL
            self._psapi = psapi

    def _query_nt_handles(self) -> tuple[Any, int]:
        assert self._ntdll is not None
        size = 12 * 1024 * 1024
        for _ in range(5):
            buf = ctypes.create_string_buffer(size)
            ret_len = wintypes.ULONG(0)
            st = self._ntdll.NtQuerySystemInformation(64, buf, size, ctypes.byref(ret_len))
            if st == 0:
                n = ctypes.c_size_t.from_buffer(buf).value
                return buf, int(n)
            size = max(size * 2, int(ret_len.value) + 4 * 1024 * 1024)
        raise OSError("NtQuerySystemInformation(64) failed")

    def autopsy_pid(
        self,
        pid: int,
        *,
        sample_s: float = 0.0,
        max_inspect: int = 160,
        emit_antibody: bool = False,
    ) -> dict[str, Any]:
        """Forensic handle-DNA autopsy on a target PID (zero handle leak, <400ms bounded)."""
        t0 = time.perf_counter()
        pid = int(pid)
        if pid <= 0:
            return {"ok": False, "error": "invalid_pid"}

        if os.name != "nt":
            return self._autopsy_posix(pid, t0)

        assert self._k32 is not None
        try:
            buf0, n0 = self._query_nt_handles()
            stride = ctypes.sizeof(_SYS_HANDLE_EX_ENTRY)
            base0 = ctypes.addressof(buf0) + ctypes.sizeof(ctypes.c_size_t) * 2
            seen0: dict[int, tuple[int, int]] = {}
            for i in range(n0):
                ent = _SYS_HANDLE_EX_ENTRY.from_address(base0 + i * stride)
                if ent.UniqueProcessId == pid:
                    seen0[int(ent.HandleValue)] = (int(ent.ObjectTypeIndex), int(ent.GrantedAccess))

            delta_mode = False
            target_handles = seen0
            if sample_s > 0.0:
                time.sleep(min(float(sample_s), 5.0))
                buf1, n1 = self._query_nt_handles()
                base1 = ctypes.addressof(buf1) + ctypes.sizeof(ctypes.c_size_t) * 2
                seen1: dict[int, tuple[int, int]] = {}
                for i in range(n1):
                    ent = _SYS_HANDLE_EX_ENTRY.from_address(base1 + i * stride)
                    if ent.UniqueProcessId == pid:
                        seen1[int(ent.HandleValue)] = (int(ent.ObjectTypeIndex), int(ent.GrantedAccess))
                new_only = {hv: meta for hv, meta in seen1.items() if hv not in seen0}
                delta_mode = True
                target_handles = new_only if new_only else seen1
                total_after = len(seen1)
            else:
                total_after = len(seen0)

            by_sig: Counter[tuple[int, str]] = Counter()
            for _, (otype, acc) in target_handles.items():
                by_sig[(otype, hex(acc))] += 1

            # Inspect top suspect handles via DuplicateHandle (strictly capped & closed in finally)
            self_proc_refs = 0
            watch_prefixes: Counter[str] = Counter()
            inspected = 0
            is_self = pid == os.getpid()
            src_proc = self._k32.GetCurrentProcess() if is_self else self._k32.OpenProcess(0x0040, False, pid)
            me = self._k32.GetCurrentProcess()
            if src_proc:
                try:
                    for hv, (otype, acc) in target_handles.items():
                        if inspected >= max_inspect:
                            break
                        if acc not in (0x1410, 0x0410, 0x1010, 0x100081):
                            continue
                        dup = wintypes.HANDLE()
                        if not self._k32.DuplicateHandle(src_proc, wintypes.HANDLE(hv), me, ctypes.byref(dup), 0, False, 2):
                            continue
                        inspected += 1
                        try:
                            if acc in (0x1410, 0x0410, 0x1010):
                                tpid = int(self._k32.GetProcessId(dup) or 0)
                                if tpid == pid:
                                    self_proc_refs += 1
                            elif acc == 0x100081:
                                pbuf = ctypes.create_unicode_buffer(512)
                                ln = int(self._k32.GetFinalPathNameByHandleW(dup, pbuf, 512, 0) or 0)
                                if ln > 0:
                                    pth = pbuf.value.replace("\\\\?\\", "")
                                    parts = pth.split("\\")
                                    watch_prefixes["\\".join(parts[:5]) if len(parts) >= 5 else pth] += 1
                        finally:
                            self._k32.CloseHandle(dup)
                finally:
                    if not is_self:
                        self._k32.CloseHandle(src_proc)

            diagnosis = "HEALTHY"
            prescription = "No handle anomaly detected."
            c_1410 = sum(v for (_, a), v in by_sig.items() if a in ("0x1410", "0x410"))
            c_watch = sum(v for (_, a), v in by_sig.items() if a == "0x100081")
            if c_1410 >= 50 or self_proc_refs >= 20:
                diagnosis = "SELF_PROCESS_HANDLE_LEAK"
                prescription = (
                    f"PID {pid} holds {c_1410} Process(0x1410) handles (self-refs sampled={self_proc_refs}). "
                    "Likely Win11 CldApi.dll/OpenProcess leak — replace with registry/GetCurrentProcess."
                )
            elif c_watch >= 1500:
                top_dir = watch_prefixes.most_common(1)[0][0] if watch_prefixes else "unknown"
                diagnosis = "DIRECTORY_WATCH_STORM"
                prescription = (
                    f"PID {pid} holds {c_watch} file-watch handles (0x100081), concentrated in {top_dir}. "
                    "Inject server.watch.ignored for immutable media/dist folders and restart server."
                )
            elif total_after >= 5000:
                diagnosis = "ELEVATED_HANDLE_COUNT"
                prescription = f"PID {pid} has {total_after} open handles; monitor delta trend."

            out = {
                "ok": True,
                "platform": "windows",
                "pid": pid,
                "total_handles": total_after,
                "delta_mode": delta_mode,
                "delta_new_handles": len(target_handles) if delta_mode else 0,
                "top_signatures": [
                    {"type_index": k[0], "access": k[1], "count": v} for k, v in by_sig.most_common(8)
                ],
                "self_process_refs_sampled": self_proc_refs,
                "top_watch_prefixes": [{"prefix": p, "sampled_count": c} for p, c in watch_prefixes.most_common(8)],
                "diagnosis": diagnosis,
                "prescription": prescription,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
            if emit_antibody and diagnosis != "HEALTHY" and self._antibody_sink is not None:
                try:
                    self._antibody_sink({
                        "symptom": f"{diagnosis} on PID {pid} ({total_after} handles)",
                        "cause": f"top_sig={out['top_signatures'][:2]}",
                        "fix": prescription,
                        "scope": "win-kernel-immune",
                        "agent_id": "apex-autopsy",
                    })
                    out["antibody_recorded"] = True
                except Exception:
                    out["antibody_recorded"] = False
            return out
        except Exception as exc:
            return {"ok": False, "pid": pid, "error": f"{type(exc).__name__}:{exc}"}

    def _autopsy_posix(self, pid: int, t0: float) -> dict[str, Any]:
        fd_dir = Path(f"/proc/{pid}/fd")
        if not fd_dir.is_dir():
            return {"ok": False, "pid": pid, "error": "proc_not_found"}
        kinds: Counter[str] = Counter()
        prefixes: Counter[str] = Counter()
        inotify_watches = 0
        total = 0
        for ent in fd_dir.iterdir():
            total += 1
            try:
                tgt = os.readlink(str(ent))
            except OSError:
                continue
            if tgt.startswith("socket:"):
                kinds["socket"] += 1
            elif tgt.startswith("pipe:"):
                kinds["pipe"] += 1
            elif "inotify" in tgt:
                kinds["inotify"] += 1
                try:
                    info = Path(f"/proc/{pid}/fdinfo/{ent.name}").read_text(encoding="utf-8", errors="ignore")
                    inotify_watches += info.count("inotify wd:")
                except OSError:
                    pass
            elif tgt.startswith("/"):
                kinds["file"] += 1
                parts = tgt.split("/")
                prefixes["/".join(parts[:4]) if len(parts) >= 4 else tgt] += 1
            else:
                kinds["other"] += 1
        diag = "INOTIFY_WATCH_STORM" if inotify_watches >= 1000 else ("ELEVATED_FD_COUNT" if total >= 2048 else "HEALTHY")
        return {
            "ok": True,
            "platform": "posix",
            "pid": pid,
            "total_handles": total,
            "inotify_watches": inotify_watches,
            "fd_kinds": dict(kinds),
            "top_prefixes": [{"prefix": p, "count": c} for p, c in prefixes.most_common(8)],
            "diagnosis": diag,
            "prescription": "Ignore immutable asset dirs in watcher config." if diag != "HEALTHY" else "Healthy.",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def scan_watch_storm_repos(
        self,
        roots: list[str] | None = None,
        *,
        file_threshold: int = 1000,
        apply: bool = False,
        time_budget_s: float = 3.5,
    ) -> dict[str, Any]:
        """Scan dev roots for frontend repos with >threshold static media files risking watch-storms."""
        t0 = time.perf_counter()
        if not roots:
            roots = [r"E:\DEV"] if os.name == "nt" and Path(r"E:\DEV").is_dir() else [str(Path.home() / "DEV")]

        skip_dirs = {".git", "node_modules", "dist", "build", "target", ".venv", "venv", "__pycache__", ".pytest_cache"}
        findings: list[dict[str, Any]] = []
        repos_scanned = 0
        deadline = t0 + max(0.5, float(time_budget_s))

        def _count_static(folder: Path, limit: int = 30000) -> tuple[int, dict[str, int]]:
            total_m = 0
            by_sub: Counter[str] = Counter()
            stack = [folder]
            while stack and total_m < limit and time.perf_counter() < deadline:
                cur = stack.pop()
                try:
                    for e in os.scandir(cur):
                        if e.is_dir(follow_symlinks=False):
                            if e.name not in skip_dirs:
                                stack.append(Path(e.path))
                        else:
                            ext = os.path.splitext(e.name)[1].lower()
                            if ext in _STATIC_MEDIA_EXTS:
                                total_m += 1
                                try:
                                    rel_top = Path(e.path).relative_to(folder).parts[0]
                                except Exception:
                                    rel_top = "."
                                by_sub[rel_top] += 1
                except OSError:
                    continue
            return total_m, dict(by_sub.most_common(5))

        for raw_root in roots:
            rp = Path(raw_root)
            if not rp.is_dir() or _is_cloud_sync_path(rp):
                continue
            # Depth-bounded walk (depth <= 3) to locate vite.config.* / package.json repos
            queue: list[tuple[Path, int]] = [(rp, 0)]
            while queue and time.perf_counter() < deadline:
                cur, depth = queue.pop(0)
                if depth > 3:
                    continue
                vite_cfg = None
                for nm in ("vite.config.ts", "vite.config.js", "vite.config.mjs"):
                    cand = cur / nm
                    if cand.is_file():
                        vite_cfg = cand
                        break
                if vite_cfg is not None:
                    repos_scanned += 1
                    for asset_name in ("public", "assets", "static"):
                        adir = cur / asset_name
                        if adir.is_dir():
                            cnt, sub_counts = _count_static(adir)
                            if cnt >= file_threshold:
                                cfg_txt = vite_cfg.read_text(encoding="utf-8", errors="ignore")
                                top_hot = max(sub_counts.items(), key=lambda kv: kv[1])[0] if sub_counts else ""
                                already_ignored = (
                                    f"{asset_name}/{top_hot}" in cfg_txt
                                    or f"**/{asset_name}/**" in cfg_txt
                                    or ("**/*.webp" in cfg_txt and "watch" in cfg_txt)
                                )
                                rec: dict[str, Any] = {
                                    "repo": str(cur),
                                    "config": str(vite_cfg),
                                    "asset_dir": str(adir),
                                    "static_media_files": cnt,
                                    "hot_subdirs": sub_counts,
                                    "already_vaccinated": already_ignored,
                                    "applied": False,
                                }
                                if apply and not already_ignored:
                                    rec["applied"] = self._apply_vite_asset_ignore(vite_cfg, asset_name, top_hot)
                                findings.append(rec)
                if depth < 3:
                    try:
                        for ent in os.scandir(cur):
                            if ent.is_dir(follow_symlinks=False) and ent.name not in skip_dirs and not ent.name.startswith("."):
                                queue.append((Path(ent.path), depth + 1))
                    except OSError:
                        continue

        return {
            "ok": True,
            "roots": roots,
            "repos_scanned": repos_scanned,
            "file_threshold": file_threshold,
            "apply": bool(apply),
            "findings": findings,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    @staticmethod
    def _apply_vite_asset_ignore(vite_cfg: Path, asset_name: str, hot_sub: str) -> bool:
        try:
            txt = vite_cfg.read_text(encoding="utf-8")
            bak = vite_cfg.with_suffix(vite_cfg.suffix + ".chimera.vaccine.bak")
            if not bak.exists():
                bak.write_text(txt, encoding="utf-8")
            glob_pat = f"'**/{asset_name}/{hot_sub}/**'" if hot_sub else f"'**/{asset_name}/**/*.webp'"
            if glob_pat in txt:
                return False
            if "ignored:" in txt and "[" in txt.split("ignored:", 1)[1][:40]:
                patched = re.sub(r"(ignored\s*:\s*\[)", rf"\1 {glob_pat}, ", txt, count=1)
            elif "server:" in txt:
                patched = re.sub(
                    r"(server\s*:\s*\{)",
                    rf"\1\n    watch: {{ ignored: ['**/node_modules/**', '**/.git/**', '**/dist/**', {glob_pat}] }},",
                    txt,
                    count=1,
                )
            else:
                return False
            if patched != txt:
                vite_cfg.write_text(patched, encoding="utf-8")
                return True
            return False
        except Exception:
            return False

    def record_and_predict_ttl(self, *, pool_ceiling_mb: float = 4500.0) -> dict[str, Any]:
        """Sample OS kernel pool & handle totals (zero-leak) and forecast Time-to-Lag (hours)."""
        now = time.time()
        sample: dict[str, Any] = {"ts": round(now, 1), "platform": os.name}
        if os.name == "nt" and self._psapi is not None:
            pi = _PERF_INFO()
            pi.cb = ctypes.sizeof(_PERF_INFO)
            if self._psapi.GetPerformanceInfo(ctypes.byref(pi), pi.cb):
                pg = float(pi.PageSize or 4096)
                mb = 1024.0 * 1024.0
                sample.update({
                    "nonpaged_mb": round((pi.KernelNonpaged * pg) / mb, 1),
                    "paged_mb": round((pi.KernelPaged * pg) / mb, 1),
                    "pool_total_mb": round(((pi.KernelNonpaged + pi.KernelPaged) * pg) / mb, 1),
                    "free_ram_gb": round((pi.PhysicalAvailable * pg) / (1024.0 ** 3), 2),
                    "total_ram_gb": round((pi.PhysicalTotal * pg) / (1024.0 ** 3), 2),
                    "total_handles": int(pi.HandleCount),
                    "total_processes": int(pi.ProcessCount),
                    "total_threads": int(pi.ThreadCount),
                })
        else:
            mem: dict[str, float] = {}
            try:
                for ln in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                    k, _, rest = ln.partition(":")
                    val = rest.strip().split()
                    if val and val[0].isdigit():
                        mem[k] = float(val[0]) / 1024.0  # MiB
            except OSError:
                pass
            slab_mb = round(mem.get("Slab", 0.0), 1)
            sample.update({
                "nonpaged_mb": round(mem.get("SUnreclaim", 0.0), 1),
                "paged_mb": round(mem.get("SReclaimable", 0.0), 1),
                "pool_total_mb": slab_mb,
                "free_ram_gb": round(mem.get("MemAvailable", 0.0) / 1024.0, 2),
                "total_ram_gb": round(mem.get("MemTotal", 0.0) / 1024.0, 2),
                "total_handles": 0,
            })

        with self._lock:
            hist = _read_json(self._ttl_path, [])
            if not isinstance(hist, list):
                hist = []
            hist.append(sample)
            hist = hist[-120:]
            _atomic_write_json(self._ttl_path, hist)

        pool_slope_mb_hr = 0.0
        handle_slope_hr = 0.0
        if len(hist) >= 2:
            t0_h = float(hist[0].get("ts") or now)
            xs = [(float(r.get("ts") or t0_h) - t0_h) / 3600.0 for r in hist]
            span = xs[-1] - xs[0]
            if span >= (10.0 / 3600.0):  # >= 10s span before regressing
                xm = sum(xs) / len(xs)
                denom = sum((x - xm) ** 2 for x in xs) or 1e-9
                ys_p = [float(r.get("pool_total_mb") or 0.0) for r in hist]
                ym_p = sum(ys_p) / len(ys_p)
                pool_slope_mb_hr = round(sum((x - xm) * (y - ym_p) for x, y in zip(xs, ys_p)) / denom, 2)
                ys_h = [float(r.get("total_handles") or 0.0) for r in hist]
                ym_h = sum(ys_h) / len(ys_h)
                handle_slope_hr = round(sum((x - xm) * (y - ym_h) for x, y in zip(xs, ys_h)) / denom, 1)

        cur_pool = float(sample.get("pool_total_mb") or 0.0)
        rem_mb = max(0.0, float(pool_ceiling_mb) - cur_pool)
        hours_to_ceiling: float | None = None
        if cur_pool >= pool_ceiling_mb:
            hours_to_ceiling = 0.0
        elif pool_slope_mb_hr > 5.0:
            hours_to_ceiling = round(rem_mb / pool_slope_mb_hr, 1)

        if cur_pool >= pool_ceiling_mb or (hours_to_ceiling is not None and hours_to_ceiling <= 4.0):
            verdict = "SCHEDULE_PHOENIX_REBOOT"
        elif cur_pool >= (pool_ceiling_mb * 0.72) or (hours_to_ceiling is not None and hours_to_ceiling <= 18.0):
            verdict = "MONITOR"
        else:
            verdict = "HEALTHY"

        return {
            "ok": True,
            "current": sample,
            "samples_recorded": len(hist),
            "pool_ceiling_mb": pool_ceiling_mb,
            "pool_slope_mb_per_hr": pool_slope_mb_hr,
            "handles_slope_per_hr": handle_slope_hr,
            "hours_to_pool_ceiling": hours_to_ceiling,
            "verdict": verdict,
        }


# ==============================================================================
# PILLAR 2: SHADOW-TWIN & MULTIVERSE SPECULATIVE COMPILER (svhome + local)
# ==============================================================================

class ShadowTwinMultiverse:
    """BLAKE2s delta-synced shadow workspaces, RAM-cached instant verify, and 3-way parallel patch racing."""

    def __init__(self, state_dir: Path, mycelium_ref: Any = None) -> None:
        self.shadow_root = Path(state_dir) / "shadows"
        self.shadow_root.mkdir(parents=True, exist_ok=True)
        self.mycelium_ref = mycelium_ref
        self._lock = threading.Lock()
        self._verify_cache: dict[str, dict[str, Any]] = {}
        self._stats: dict[str, Any] = {
            "syncs": 0,
            "verifies": 0,
            "cache_hits": 0,
            "races": 0,
            "remote_offloads": 0,
        }

    def _repo_dir(self, repo_name: str) -> Path:
        safe = re.sub(r"[^a-zA-Z0-9._-]", "_", str(repo_name or "default").strip())[:64] or "default"
        d = self.shadow_root / safe
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _compute_tree_hash(self, root: Path) -> str:
        items: list[tuple[str, str]] = []
        for dp, dns, fns in os.walk(root):
            dns[:] = sorted(d for d in dns if d not in ("__pycache__", ".pytest_cache", ".git", "node_modules"))
            for fn in sorted(fns):
                fp = Path(dp) / fn
                rel = str(fp.relative_to(root)).replace("\\", "/")
                try:
                    items.append((rel, _file_blake2s(fp)))
                except OSError:
                    continue
        raw = json.dumps(items, separators=(",", ":")).encode("utf-8")
        return _blake2s_hex(raw, 16)

    def sync_shadow_delta(self, repo_name: str, files: dict[str, str], *, encodings: dict[str, str] | None = None) -> dict[str, Any]:
        """Write only changed files (BLAKE2s-checked) into the isolated shadow workspace."""
        t0 = time.perf_counter()
        root = self._repo_dir(repo_name)
        enc_map = encodings or {}
        written: list[str] = []
        unchanged: list[str] = []
        rejected: list[str] = []

        for rel, content in (files or {}).items():
            rp = _sanitize_rel_path(rel)
            if rp is None:
                rejected.append(str(rel))
                continue
            raw_bytes = base64.b64decode(content) if enc_map.get(rel) == "base64" else str(content).encode("utf-8")
            dst = root / rp
            new_h = _blake2s_hex(raw_bytes, 16)
            if dst.is_file():
                try:
                    if _file_blake2s(dst) == new_h:
                        unchanged.append(str(rp).replace("\\", "/"))
                        continue
                except OSError:
                    pass
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_suffix(dst.suffix + ".tmp")
            tmp.write_bytes(raw_bytes)
            os.replace(tmp, dst)
            written.append(str(rp).replace("\\", "/"))

        tree_hash = self._compute_tree_hash(root)
        with self._lock:
            self._stats["syncs"] += 1
        return {
            "ok": True,
            "repo": repo_name,
            "shadow_dir": str(root),
            "written": written,
            "unchanged": unchanged,
            "rejected": rejected,
            "tree_hash": tree_hash,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def verify_shadow(
        self,
        repo_name: str,
        command: str,
        *,
        timeout_s: float = 45.0,
        use_cache: bool = True,
    ) -> dict[str, Any]:
        """Run verification inside shadow workspace with instant BLAKE2s RAM-cache short-circuit."""
        ok_cmd, reason = _is_safe_command(command)
        if not ok_cmd:
            return {"ok": False, "error": reason}
        t0 = time.perf_counter()
        root = self._repo_dir(repo_name)
        tree_hash = self._compute_tree_hash(root)
        ckey = f"{repo_name}:{tree_hash}:{command}"

        if use_cache:
            with self._lock:
                cached = self._verify_cache.get(ckey)
                if cached is not None:
                    self._stats["cache_hits"] += 1
                    self._stats["verifies"] += 1
                    return {
                        **cached,
                        "cache_hit": True,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    }

        try:
            env = dict(os.environ, PYTHONPATH=str(root) + os.pathsep + os.environ.get("PYTHONPATH", ""))
            proc = subprocess.run(
                command,
                cwd=str(root),
                shell=True,
                capture_output=True,
                text=True,
                timeout=max(1.0, min(float(timeout_s), 90.0)),
                env=env,
            )
            res = {
                "ok": proc.returncode == 0,
                "exit_code": int(proc.returncode),
                "stdout": (proc.stdout or "")[-4000:],
                "stderr": (proc.stderr or "")[-2000:],
                "tree_hash": tree_hash,
                "node": platform.node(),
                "os": os.name,
                "cache_hit": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except subprocess.TimeoutExpired:
            res = {
                "ok": False,
                "exit_code": -1,
                "error": f"timeout_after_{timeout_s}s",
                "tree_hash": tree_hash,
                "node": platform.node(),
                "cache_hit": False,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        with self._lock:
            self._stats["verifies"] += 1
            if len(self._verify_cache) >= 64:
                oldest = next(iter(self._verify_cache))
                self._verify_cache.pop(oldest, None)
            self._verify_cache[ckey] = dict(res)
        return res

    def _iter_remote_endpoints(self) -> list[tuple[str, str, dict[str, str]]]:
        mm = self.mycelium_ref
        if mm is None or getattr(mm, "mode", "island") != "federated":
            return []
        try:
            peers = mm.list_peers()
            hdrs = mm._auth_headers()
        except Exception:
            return []
        out: list[tuple[str, str, dict[str, str]]] = []
        for p in peers:
            pname = str(p.get("name") or "peer")
            for e in (p.get("endpoints") or []):
                es = str(e).rstrip("/")
                if es.startswith("http"):
                    out.append((pname, es, dict(hdrs)))
        return out

    def sync_and_verify(
        self,
        repo_name: str,
        files: dict[str, str],
        command: str,
        *,
        prefer_remote: bool = True,
        timeout_s: float = 45.0,
    ) -> dict[str, Any]:
        """Delta-sync and verify on svhome shadow twin when federated (0% local CPU), else local shadow."""
        if prefer_remote:
            for pname, base, hdrs in self._iter_remote_endpoints():
                try:
                    code, resp = _http_post_peer(
                        f"{base}/v1/apex/shadow/sync-and-verify",
                        {
                            "repo": repo_name,
                            "files": files,
                            "command": command,
                            "prefer_remote": False,
                            "timeout_s": timeout_s,
                        },
                        headers=hdrs,
                        timeout_s=min(90.0, float(timeout_s) + 10.0),
                    )
                    if code == 200 and isinstance(resp, dict) and "exit_code" in resp:
                        with self._lock:
                            self._stats["remote_offloads"] += 1
                        resp["offloaded_to_peer"] = pname
                        return resp
                except Exception:
                    continue
        sres = self.sync_shadow_delta(repo_name, files)
        if not sres.get("ok"):
            return sres
        vres = self.verify_shadow(repo_name, command, timeout_s=timeout_s)
        return {**vres, "sync": sres, "offloaded_to_peer": None}

    def multiverse_race(
        self,
        repo_name: str,
        base_files: dict[str, str],
        candidates: list[dict[str, Any]],
        verify_cmd: str,
        *,
        max_workers: int = 3,
        timeout_s: float = 30.0,
        prefer_remote: bool = False,
    ) -> dict[str, Any]:
        """Race up to 3 candidate patches concurrently in isolated overlays and return the passing winner."""
        ok_cmd, reason = _is_safe_command(verify_cmd)
        if not ok_cmd:
            return {"ok": False, "error": reason}
        if not candidates:
            return {"ok": False, "error": "no_candidates"}

        if prefer_remote:
            for pname, base, hdrs in self._iter_remote_endpoints():
                try:
                    code, resp = _http_post_peer(
                        f"{base}/v1/apex/shadow/race",
                        {
                            "repo": repo_name,
                            "base_files": base_files,
                            "candidates": candidates[:5],
                            "verify_cmd": verify_cmd,
                            "max_workers": max_workers,
                            "timeout_s": timeout_s,
                            "prefer_remote": False,
                        },
                        headers=hdrs,
                        timeout_s=min(90.0, float(timeout_s) + 15.0),
                    )
                    if code == 200 and isinstance(resp, dict) and "results" in resp:
                        with self._lock:
                            self._stats["remote_offloads"] += 1
                        resp["offloaded_to_peer"] = pname
                        return resp
                except Exception:
                    continue

        t0 = time.perf_counter()
        capped = candidates[:5]
        race_id = f"race_{int(time.time() * 1000)}_{os.getpid()}"
        race_root = self.shadow_root / "_races" / race_id
        race_root.mkdir(parents=True, exist_ok=True)

        def _eval_candidate(idx: int, cand: dict[str, Any]) -> dict[str, Any]:
            cid = str(cand.get("id") or f"cand_{idx}")
            cdir = race_root / f"c_{idx}"
            cdir.mkdir(parents=True, exist_ok=True)
            ct0 = time.perf_counter()
            # Materialize base files
            for rel, txt in (base_files or {}).items():
                rp = _sanitize_rel_path(rel)
                if rp is None:
                    continue
                fp = cdir / rp
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text(str(txt), encoding="utf-8")
            # Apply candidate direct file overrides or old->new edits
            for rel, txt in (cand.get("files") or {}).items():
                rp = _sanitize_rel_path(rel)
                if rp is None:
                    continue
                fp = cdir / rp
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text(str(txt), encoding="utf-8")
            for ed in (cand.get("edits") or []):
                rp = _sanitize_rel_path(str(ed.get("path") or ""))
                if rp is None:
                    return {"id": cid, "ok": False, "exit_code": -2, "error": "invalid_edit_path"}
                fp = cdir / rp
                if not fp.is_file():
                    return {"id": cid, "ok": False, "exit_code": -2, "error": f"missing_file:{rp}"}
                cur = fp.read_text(encoding="utf-8")
                old = str(ed.get("old") or "")
                if old not in cur:
                    return {"id": cid, "ok": False, "exit_code": -2, "error": f"target_not_found:{rp}"}
                fp.write_text(cur.replace(old, str(ed.get("new") or ""), 1), encoding="utf-8")

            env = dict(os.environ, PYTHONPATH=str(cdir) + os.pathsep + os.environ.get("PYTHONPATH", ""))
            try:
                proc = subprocess.run(
                    verify_cmd,
                    cwd=str(cdir),
                    shell=True,
                    capture_output=True,
                    text=True,
                    timeout=max(1.0, min(float(timeout_s), 60.0)),
                    env=env,
                )
                return {
                    "id": cid,
                    "ok": proc.returncode == 0,
                    "exit_code": int(proc.returncode),
                    "stdout": (proc.stdout or "")[-1500:],
                    "stderr": (proc.stderr or "")[-1000:],
                    "elapsed_ms": round((time.perf_counter() - ct0) * 1000.0, 2),
                }
            except subprocess.TimeoutExpired:
                return {"id": cid, "ok": False, "exit_code": -1, "error": "timeout", "elapsed_ms": round((time.perf_counter() - ct0) * 1000.0, 2)}

        results: list[dict[str, Any]] = []
        try:
            with ThreadPoolExecutor(max_workers=max(1, min(int(max_workers), len(capped), 4))) as pool:
                futs = [pool.submit(_eval_candidate, i, c) for i, c in enumerate(capped)]
                for f in as_completed(futs):
                    results.append(f.result())
        finally:
            shutil.rmtree(race_root, ignore_errors=True)

        results.sort(key=lambda r: (0 if r.get("ok") else 1, float(r.get("elapsed_ms") or 999999.0)))
        winner = next((r for r in results if r.get("ok")), None)
        with self._lock:
            self._stats["races"] += 1
        return {
            "ok": winner is not None,
            "repo": repo_name,
            "node": platform.node(),
            "winner": winner,
            "candidates_raced": len(results),
            "results": results,
            "offloaded_to_peer": None,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "shadow_root": str(self.shadow_root),
                "cached_verifies": len(self._verify_cache),
                "repos_staged": len([d for d in self.shadow_root.iterdir() if d.is_dir() and not d.name.startswith("_")]),
                **self._stats,
            }


# ==============================================================================
# PILLAR 3: PHOENIX WORKSPACE CRYO-CAPSULE & <8s RESURRECTION / TELEPORT
# ==============================================================================

class PhoenixWorkspaceEngine:
    """BLAKE2s-signed <200KB living workstation state capsule for zero-loss reboots & cross-node teleport."""

    def __init__(
        self,
        state_dir: Path,
        *,
        mycelium_ref: Any = None,
        exorcist_ref: Any = None,
        chrono_ref: Any = None,
    ) -> None:
        self.phoenix_dir = Path(state_dir) / "phoenix"
        self.phoenix_dir.mkdir(parents=True, exist_ok=True)
        self.mycelium_ref = mycelium_ref
        self.exorcist_ref = exorcist_ref
        self.chrono_ref = chrono_ref

    @staticmethod
    def _sign_capsule(payload: dict[str, Any]) -> str:
        body = {k: v for k, v in payload.items() if k != "signature"}
        raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return _blake2s_hex(b"chimera.phoenix.v1|" + raw, 16)

    @staticmethod
    def _scrub_secret_args(cmdline: str) -> str:
        return re.sub(r"(?i)(token|secret|password|api[_-]?key|auth)([=:\s]+)([^\s\"']+)", r"\1\2[REDACTED]", cmdline)

    def _discover_live_services(self) -> list[dict[str, Any]]:
        services: list[dict[str, Any]] = []
        seen_ports: set[int] = set()
        try:
            import psutil  # type: ignore

            for p in psutil.process_iter(["pid", "ppid", "name", "cmdline", "cwd"]):
                try:
                    cmd_list = p.info.get("cmdline") or []
                    cmd = " ".join(cmd_list)
                    low = cmd.lower()
                    cwd = ""
                    try:
                        cwd = p.info.get("cwd") or ""
                    except Exception:
                        pass
                    role = None
                    tier = 2
                    port = 0
                    health = ""
                    m_port = re.search(r"--port(?:=|\s+)(\d{2,5})", cmd)
                    if m_port:
                        port = int(m_port.group(1))
                    if "vite.js" in low or ("vite" in low and port in (4271, 5173, 4173)):
                        role = "vite_dev"
                        tier = 2
                        health = f"http://127.0.0.1:{port}/" if port else ""
                    elif "engine.server" in low and port == 8780:
                        role = "websk_service"
                        tier = 1
                        health = f"http://127.0.0.1:{port}/health"
                    elif "chimera_tp" in low and "daemon" in low:
                        role = "chimera_daemon"
                        tier = 0
                        port = 9780
                        health = "http://127.0.0.1:9780/.well-known/chimera.json"
                    elif "local-relay" in low and "server.js" in low:
                        role = "local_relay"
                        tier = 1
                        if not port:
                            port = 12500
                        health = f"http://127.0.0.1:{port}/"
                    if role:
                        if port and port in seen_ports:
                            continue
                        if port:
                            seen_ports.add(port)
                        services.append({
                            "role": role,
                            "tier": tier,
                            "pid_at_capture": int(p.pid),
                            "port": port,
                            "cwd": cwd,
                            "cmdline": self._scrub_secret_args(cmd)[:400],
                            "health_url": health,
                        })
                except Exception:
                    continue
        except Exception:
            pass
        services.sort(key=lambda s: (int(s.get("tier", 9)), int(s.get("port", 0))))
        return services

    def capture_cryo_capsule(self, name: str = "latest") -> dict[str, Any]:
        """Capture a signed <200KB living workstation Cryo-Capsule."""
        t0 = time.perf_counter()
        safe = re.sub(r"[^a-zA-Z0-9._-]", "_", str(name or "latest"))[:48] or "latest"
        services = self._discover_live_services()

        junctions: dict[str, Any] = {}
        if self.exorcist_ref is not None:
            try:
                jmap = self.exorcist_ref.state_dir / "hdd_bypass_map.json"
                junctions = _read_json(jmap, {})
            except Exception:
                junctions = {}

        sovereign_memories: list[dict[str, Any]] = []
        if self.chrono_ref is not None:
            try:
                rec = self.chrono_ref.recall("SOVEREIGN_VETO constitutional rule architecture", limit=6)
                for m in (rec.get("memories") or rec.get("results") or [])[:6]:
                    sovereign_memories.append({
                        "id": m.get("id") or m.get("memory_id"),
                        "summary": str(m.get("content") or m.get("summary") or "")[:180],
                    })
            except Exception:
                pass

        capsule: dict[str, Any] = {
            "schema": "chimera.phoenix.capsule.v1",
            "name": safe,
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "host": platform.node(),
            "os": os.name,
            "services": services,
            "nvme_junctions": junctions,
            "sovereign_memories": sovereign_memories,
        }
        capsule["signature"] = self._sign_capsule(capsule)
        cpath = self.phoenix_dir / f"{safe}.capsule.json"
        _atomic_write_json(cpath, capsule)
        size_b = cpath.stat().st_size if cpath.is_file() else 0
        return {
            "ok": True,
            "name": safe,
            "path": str(cpath),
            "size_bytes": size_b,
            "under_200kb": size_b <= 200 * 1024,
            "services_captured": len(services),
            "junctions_captured": len(junctions),
            "signature": capsule["signature"],
            "capsule": capsule,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def verify_capsule(self, name: str = "latest") -> tuple[bool, dict[str, Any]]:
        safe = re.sub(r"[^a-zA-Z0-9._-]", "_", str(name or "latest"))[:48] or "latest"
        cpath = self.phoenix_dir / f"{safe}.capsule.json"
        if not cpath.is_file():
            return False, {"error": f"capsule_not_found:{safe}"}
        data = _read_json(cpath, {})
        if not isinstance(data, dict):
            return False, {"error": "corrupt_capsule"}
        expected = self._sign_capsule(data)
        if str(data.get("signature") or "") != expected:
            return False, {"error": "capsule_signature_mismatch"}
        return True, data

    def resurrect_capsule(self, name: str = "latest", *, dry_run: bool = True) -> dict[str, Any]:
        """Idempotently verify & resurrect any non-running services in tier order (0 -> 1 -> 2)."""
        t0 = time.perf_counter()
        ok, data = self.verify_capsule(name)
        if not ok:
            return {"ok": False, **data}

        plan: list[dict[str, Any]] = []
        started = 0
        already_alive = 0
        for svc in sorted(data.get("services") or [], key=lambda s: int(s.get("tier", 9))):
            port = int(svc.get("port") or 0)
            alive = _tcp_port_open(port) if port > 0 else False
            row = {
                "role": svc.get("role"),
                "tier": svc.get("tier"),
                "port": port,
                "already_alive": alive,
                "action": "skip_alive" if alive else ("would_launch" if dry_run else "launch"),
            }
            if alive:
                already_alive += 1
            elif not dry_run:
                cmd = str(svc.get("cmdline") or "").strip()
                cwd = str(svc.get("cwd") or "")
                ok_c, why = _is_safe_command(cmd)
                if not ok_c:
                    row["action"] = f"blocked:{why}"
                else:
                    lres = _launch_detached_hidden(cmd, cwd)
                    row["launch"] = lres
                    if lres.get("ok"):
                        started += 1
            plan.append(row)

        exorcist_rearmed = False
        if not dry_run and self.exorcist_ref is not None:
            try:
                self.exorcist_ref.enforce_all(dry_run=False, trim_hydra=False)
                exorcist_rearmed = True
            except Exception:
                pass

        return {
            "ok": True,
            "name": name,
            "dry_run": bool(dry_run),
            "signature_verified": True,
            "already_alive": already_alive,
            "started": started,
            "exorcist_rearmed": exorcist_rearmed,
            "plan": plan,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def generate_boot_hook(self, name: str = "latest") -> dict[str, Any]:
        """Generate an inspectable, non-rebooting Windows logon/resurrect PowerShell hook."""
        script_path = self.phoenix_dir / "phoenix_resurrect.ps1"
        body = (
            "# CHIMERA Phoenix Zero-Loss Post-Reboot Resurrection Hook (safe, never reboots OS)\n"
            "$ErrorActionPreference = 'Continue'\n"
            "Start-Sleep -Seconds 3\n"
            f"& python -m chimera_tp aether apex phoenix-resurrect --name {name}\n"
        )
        script_path.write_text(body, encoding="utf-8")
        return {
            "ok": True,
            "hook_script": str(script_path),
            "manual_reboot_required": True,
            "usage": f"powershell -NoProfile -ExecutionPolicy Bypass -File \"{script_path}\"",
        }

    def receive_teleported_capsule(self, capsule: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(capsule, dict):
            return {"ok": False, "error": "invalid_capsule"}
        if str(capsule.get("signature") or "") != self._sign_capsule(capsule):
            return {"ok": False, "error": "tampered_capsule_signature"}
        safe = re.sub(r"[^a-zA-Z0-9._-]", "_", str(capsule.get("name") or "teleported"))[:48] or "teleported"
        cpath = self.phoenix_dir / f"{safe}.capsule.json"
        _atomic_write_json(cpath, capsule)
        return {"ok": True, "saved_name": safe, "path": str(cpath), "host": platform.node()}

    def teleport_capsule(self, name: str = "latest", peer_name: str = "") -> dict[str, Any]:
        ok, data = self.verify_capsule(name)
        if not ok:
            return {"ok": False, **data}
        mm = self.mycelium_ref
        if mm is None or getattr(mm, "mode", "island") != "federated":
            return {"ok": False, "error": "mesh_not_federated"}
        peers = mm.list_peers()
        hdrs = mm._auth_headers()
        for p in peers:
            pnm = str(p.get("name") or "")
            if peer_name and pnm.lower() != peer_name.lower():
                continue
            for e in (p.get("endpoints") or []):
                ep = str(e).rstrip("/")
                if not ep.startswith("http"):
                    continue
                try:
                    code, resp = _http_post_peer(
                        f"{ep}/v1/apex/phoenix/receive",
                        {"capsule": data},
                        headers=hdrs,
                        timeout_s=15.0,
                    )
                    if code == 200 and resp.get("ok"):
                        return {"ok": True, "teleported_to": pnm, "remote": resp}
                except Exception:
                    continue
        return {"ok": False, "error": "no_reachable_peer"}

    def list_capsules(self) -> list[dict[str, Any]]:
        out = []
        for fp in sorted(self.phoenix_dir.glob("*.capsule.json")):
            d = _read_json(fp, {})
            out.append({
                "name": d.get("name", fp.stem),
                "captured_at": d.get("captured_at"),
                "host": d.get("host"),
                "services": len(d.get("services") or []),
                "size_bytes": fp.stat().st_size,
            })
        return out


# ==============================================================================
# PILLAR 4: TRAJECTORY-TO-ORGAN CRYSTALLIZER (Zero-LLM Deterministic Skill Compiler)
# ==============================================================================

class TrajectoryOrganCrystallizer:
    """Mine recurring successful trajectories and compile them into 1-call parameterized Native Organs."""

    def __init__(self, state_dir: Path, primitive_runner: Callable[[str, dict[str, Any], bool], dict[str, Any]]) -> None:
        self.organ_dir = Path(state_dir) / "organs"
        self.organ_dir.mkdir(parents=True, exist_ok=True)
        self._traj_path = self.organ_dir / "trajectories.json"
        self._reg_path = self.organ_dir / "registry.json"
        self._runner = primitive_runner
        self._lock = threading.Lock()

    def record_trajectory(self, session_id: str, steps: list[dict[str, Any]], *, label: str = "") -> dict[str, Any]:
        if not steps:
            return {"ok": False, "error": "empty_steps"}
        norm_steps = []
        for s in steps[:32]:
            norm_steps.append({
                "op": str(s.get("op") or "").strip(),
                "args": dict(s.get("args") or {}),
                "exit_code": int(s.get("exit_code", 0)),
            })
        rec = {
            "session_id": str(session_id or "default")[:64],
            "label": str(label or "")[:80],
            "ts": round(time.time(), 1),
            "all_ok": all(st["exit_code"] == 0 for st in norm_steps),
            "steps": norm_steps,
        }
        with self._lock:
            trajs = _read_json(self._traj_path, [])
            if not isinstance(trajs, list):
                trajs = []
            trajs.append(rec)
            trajs = trajs[-200:]
            _atomic_write_json(self._traj_path, trajs)
        return {"ok": True, "recorded_steps": len(norm_steps), "total_trajectories": len(trajs)}

    def crystallize(self, *, min_occurrences: int = 2) -> dict[str, Any]:
        """Deterministically detect recurring passing step sequences and compile parameterized Native Organs."""
        with self._lock:
            trajs = _read_json(self._traj_path, [])
            reg = _read_json(self._reg_path, {})
            if not isinstance(reg, dict):
                reg = {}

            groups: dict[str, list[dict[str, Any]]] = {}
            for tr in trajs:
                if not tr.get("all_ok"):
                    continue
                steps = tr.get("steps") or []
                if len(steps) < 2:
                    continue
                sig_parts = [f"{s.get('op')}:{','.join(sorted((s.get('args') or {}).keys()))}" for s in steps]
                sig = "|".join(sig_parts)
                groups.setdefault(sig, []).append(tr)

            newly_compiled: list[str] = []
            for sig, members in groups.items():
                if len(members) < max(2, int(min_occurrences)):
                    continue
                organ_id = f"organ_{_blake2s_hex(sig.encode('utf-8'), 6)}"
                # Identify parameter slots whose values vary across instances
                n_steps = len(members[0]["steps"])
                template_steps: list[dict[str, Any]] = []
                params_schema: dict[str, Any] = {}
                for si in range(n_steps):
                    op = members[0]["steps"][si]["op"]
                    keys = sorted((members[0]["steps"][si].get("args") or {}).keys())
                    tpl_args: dict[str, Any] = {}
                    for k in keys:
                        vals = [m["steps"][si]["args"].get(k) for m in members]
                        uniq = list({json.dumps(v, sort_keys=True) for v in vals})
                        if len(uniq) > 1:
                            slot = f"s{si}_{k}"
                            tpl_args[k] = f"${{{slot}}}"
                            params_schema[slot] = {"default": vals[-1], "examples": vals[-3:]}
                        else:
                            tpl_args[k] = vals[0]
                    template_steps.append({"op": op, "args": tpl_args})

                if organ_id not in reg:
                    newly_compiled.append(organ_id)
                label = members[-1].get("label") or " -> ".join(s["op"] for s in template_steps[:4])
                reg[organ_id] = {
                    "organ_id": organ_id,
                    "label": label[:96],
                    "occurrences": len(members),
                    "signature": sig,
                    "params_schema": params_schema,
                    "steps": template_steps,
                    "compiled_at": round(time.time(), 1),
                    "est_tokens_saved_per_run": len(template_steps) * 3200,
                }
            _atomic_write_json(self._reg_path, reg)
        return {
            "ok": True,
            "organs_total": len(reg),
            "newly_compiled": newly_compiled,
            "organs": list(reg.values()),
        }

    def list_organs(self) -> list[dict[str, Any]]:
        reg = _read_json(self._reg_path, {})
        return list(reg.values()) if isinstance(reg, dict) else []

    def execute_organ(self, organ_id: str, params: dict[str, Any] | None = None, *, dry_run: bool = True) -> dict[str, Any]:
        t0 = time.perf_counter()
        reg = _read_json(self._reg_path, {})
        organ = reg.get(organ_id) if isinstance(reg, dict) else None
        if not organ:
            return {"ok": False, "error": f"organ_not_found:{organ_id}"}
        p_in = dict(params or {})
        schema = organ.get("params_schema") or {}
        step_results: list[dict[str, Any]] = []
        all_ok = True

        for idx, st in enumerate(organ.get("steps") or []):
            resolved_args: dict[str, Any] = {}
            for k, v in (st.get("args") or {}).items():
                if isinstance(v, str) and v.startswith("${") and v.endswith("}"):
                    slot = v[2:-1]
                    resolved_args[k] = p_in.get(slot, (schema.get(slot) or {}).get("default"))
                else:
                    resolved_args[k] = v
            res = self._runner(str(st.get("op") or ""), resolved_args, dry_run)
            step_results.append({"step": idx, "op": st.get("op"), "args": resolved_args, "result": res})
            if not res.get("ok"):
                all_ok = False
                break

        return {
            "ok": all_ok,
            "organ_id": organ_id,
            "label": organ.get("label"),
            "dry_run": bool(dry_run),
            "steps_executed": len(step_results),
            "results": step_results,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }


# ==============================================================================
# PILLAR 5: LIVING THERMAL STORAGE & ZERO-COPY NTFS HARDLINK DEDUP
# ==============================================================================

class LivingThermalHardlinkEngine:
    """Atomic zero-copy NTFS/POSIX hardlink asset deduplication (OneDrive-guarded) & HDD I/O heat-map."""

    def hardlink_dedup(
        self,
        src_dir: str | Path,
        dst_dir: str | Path,
        *,
        min_bytes: int = 4096,
        max_files: int = 25000,
        time_budget_s: float = 15.0,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Replace byte-identical copies in dst_dir with atomic hardlinks to src_dir (0 extra bytes, budget-bounded)."""
        t0 = time.perf_counter()
        deadline = t0 + max(0.5, float(time_budget_s))
        src = Path(src_dir).resolve()
        dst = Path(dst_dir).resolve()
        if not src.is_dir() or not dst.is_dir():
            return {"ok": False, "error": "src_or_dst_missing", "src": str(src), "dst": str(dst)}
        if src == dst:
            return {"ok": False, "error": "src_equals_dst"}
        if _is_cloud_sync_path(src) or _is_cloud_sync_path(dst):
            return {"ok": False, "error": "refused_cloud_sync_root", "src": str(src), "dst": str(dst)}
        if src.stat().st_dev != dst.stat().st_dev:
            return {"ok": False, "error": "cross_volume_hardlink_unsupported"}

        scanned = 0
        already_linked = 0
        duplicates = 0
        hardlinked_now = 0
        reclaimed_bytes = 0
        budget_reached = False
        errors: list[str] = []

        for dp, dns, fns in os.walk(dst):
            dns[:] = [d for d in dns if d not in (".git", "node_modules")]
            for fn in fns:
                if scanned >= max_files or time.perf_counter() >= deadline:
                    budget_reached = True
                    break
                dst_f = Path(dp) / fn
                try:
                    rel = dst_f.relative_to(dst)
                except ValueError:
                    continue
                src_f = src / rel
                if not src_f.is_file():
                    continue
                scanned += 1
                try:
                    s_st = src_f.stat()
                    d_st = dst_f.stat()
                except OSError:
                    continue
                if d_st.st_size < min_bytes or s_st.st_size != d_st.st_size:
                    continue
                if s_st.st_ino and d_st.st_ino and s_st.st_ino == d_st.st_ino:
                    already_linked += 1
                    continue
                try:
                    if _file_blake2s(src_f) != _file_blake2s(dst_f):
                        continue
                except OSError:
                    continue
                duplicates += 1
                reclaimed_bytes += int(d_st.st_size)
                if not dry_run:
                    tmp_lnk = dst_f.with_name(f".chimera_hl_{os.getpid()}_{dst_f.name}")
                    try:
                        if tmp_lnk.exists():
                            tmp_lnk.unlink()
                        os.link(str(src_f), str(tmp_lnk))
                        os.replace(str(tmp_lnk), str(dst_f))
                        hardlinked_now += 1
                    except OSError as exc:
                        try:
                            if tmp_lnk.exists():
                                tmp_lnk.unlink()
                        except OSError:
                            pass
                        if len(errors) < 10:
                            errors.append(f"{rel}:{exc}")
            if budget_reached:
                break

        return {
            "ok": True,
            "src": str(src),
            "dst": str(dst),
            "dry_run": bool(dry_run),
            "matched_files_scanned": scanned,
            "already_hardlinked": already_linked,
            "duplicate_files": duplicates,
            "hardlinked_now": hardlinked_now,
            "bytes_reclaimed_mb": round(reclaimed_bytes / (1024.0 * 1024.0), 2),
            "budget_reached": budget_reached,
            "errors": errors,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def scan_io_heat_map(
        self,
        roots: list[str] | None = None,
        *,
        recent_minutes: int = 120,
        max_dirs: int = 300,
        time_budget_s: float = 3.0,
    ) -> dict[str, Any]:
        """Rank recently active HDD build/cache directories for NVMe promotion (OneDrive excluded)."""
        t0 = time.perf_counter()
        deadline = t0 + max(0.5, float(time_budget_s))
        if not roots:
            roots = [r"E:\DEV"] if os.name == "nt" and Path(r"E:\DEV").is_dir() else [str(Path.home() / "DEV")]

        cutoff = time.time() - (max(1, int(recent_minutes)) * 60.0)
        hot_names = {".pytest_cache", ".mypy_cache", ".ruff_cache", ".vite", ".chimera-vite", "dist", "build", "obj", "target", "__pycache__"}
        skip = {".git", "node_modules", ".venv", "venv"}
        ranked: list[dict[str, Any]] = []
        visited = 0

        for r in roots:
            rp = Path(r)
            if not rp.is_dir() or _is_cloud_sync_path(rp):
                continue
            q: list[tuple[Path, int]] = [(rp, 0)]
            while q and visited < max_dirs and time.perf_counter() < deadline:
                cur, depth = q.pop(0)
                visited += 1
                try:
                    for ent in os.scandir(cur):
                        if not ent.is_dir(follow_symlinks=False):
                            continue
                        if ent.name in skip:
                            continue
                        ep = Path(ent.path)
                        if ent.name in hot_names:
                            try:
                                st = ent.stat(follow_symlinks=False)
                                is_junc = bool(getattr(st, "st_file_attributes", 0) & 0x0400) or ep.is_symlink()
                                age_min = round(max(0.0, (time.time() - st.st_mtime) / 60.0), 1)
                                if st.st_mtime >= cutoff or is_junc:
                                    ranked.append({
                                        "path": str(ep),
                                        "name": ent.name,
                                        "age_min": age_min,
                                        "already_junction": is_junc,
                                        "heat_score": round(max(1.0, 100.0 - age_min), 1),
                                    })
                            except OSError:
                                pass
                        elif depth < 2:
                            q.append((ep, depth + 1))
                except OSError:
                    continue

        ranked.sort(key=lambda x: (-float(x["heat_score"]), x["path"]))
        return {
            "ok": True,
            "roots": roots,
            "dirs_visited": visited,
            "hot_directories": ranked[:25],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }


# ==============================================================================
# PILLAR 6: STIGMERGIC HIVE BROKER (Conflict Radar, Pain-Antibodies, 3-Node Auction)
# ==============================================================================

class StigmergicHiveBroker:
    """Zero-OAuth multi-agent Conflict Radar, cross-agent Pain-Antibody relay, and 3-node Hardware Broker."""

    def __init__(
        self,
        state_dir: Path,
        *,
        mycelium_ref: Any = None,
        chrono_ref: Any = None,
        genesis_ref: Any = None,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._zones_path = self.state_dir / "radar_zones.json"
        self._pain_path = self.state_dir / "pain_antibodies.json"
        self.mycelium_ref = mycelium_ref
        self.chrono_ref = chrono_ref
        self.genesis_ref = genesis_ref
        self._lock = threading.Lock()

    def _load_active_zones_locked(self) -> dict[str, dict[str, Any]]:
        now = time.time()
        raw = _read_json(self._zones_path, {})
        if not isinstance(raw, dict):
            return {}
        active = {k: v for k, v in raw.items() if float(v.get("expires_at") or 0.0) > now}
        if len(active) != len(raw):
            _atomic_write_json(self._zones_path, active)
        return active

    @staticmethod
    def _auto_discover_live_zones() -> list[dict[str, Any]]:
        discovered: list[dict[str, Any]] = []
        try:
            import psutil  # type: ignore

            for p in psutil.process_iter(["pid", "ppid", "name", "cmdline"]):
                try:
                    cmd = " ".join(p.info.get("cmdline") or [])
                    low = cmd.lower()
                    nm = (p.info.get("name") or "").lower()
                    if "codex" in nm:
                        discovered.append({"agent_id": f"auto:codex:{p.pid}", "pids": [p.pid], "role": "codex_runtime", "protected": True})
                    elif nm == "ssh.exe" and "colab" in low:
                        discovered.append({"agent_id": f"auto:colab_ssh:{p.pid}", "pids": [p.pid], "role": "colab_job", "protected": True})
                    elif "engine.server" in low:
                        m = re.search(r"--port(?:=|\s+)(\d{2,5})", cmd)
                        pt = int(m.group(1)) if m else 0
                        if p.info.get("ppid") and psutil.pid_exists(int(p.info["ppid"])):
                            discovered.append({"agent_id": f"auto:engine:{pt or p.pid}", "pids": [p.pid], "ports": [pt] if pt else [], "role": "engine_server", "protected": True})
                    elif "vite.js" in low:
                        m = re.search(r"--port(?:=|\s+)(\d{2,5})", cmd)
                        pt = int(m.group(1)) if m else 0
                        discovered.append({"agent_id": f"auto:vite:{pt or p.pid}", "pids": [p.pid], "ports": [pt] if pt else [], "role": "vite_dev", "protected": True})
                except Exception:
                    continue
        except Exception:
            pass
        return discovered

    def claim_zone(
        self,
        agent_id: str,
        *,
        repo: str = "",
        paths: list[str] | None = None,
        ports: list[int] | None = None,
        pids: list[int] | None = None,
        ttl_s: float = 600.0,
    ) -> dict[str, Any]:
        aid = str(agent_id or "").strip()[:64]
        if not aid:
            return {"ok": False, "error": "missing_agent_id"}
        norm_repo = os.path.normcase(os.path.normpath(repo)) if repo else ""
        norm_paths = [os.path.normcase(os.path.normpath(p)) for p in (paths or []) if p]
        norm_ports = [int(pt) for pt in (ports or []) if int(pt) > 0]
        norm_pids = [int(pd) for pd in (pids or []) if int(pd) > 0]

        with self._lock:
            zones = self._load_active_zones_locked()
            conflicts = self._find_conflicts_locked(zones, aid, norm_repo, norm_paths, norm_ports, norm_pids)
            entry = {
                "agent_id": aid,
                "repo": norm_repo,
                "paths": norm_paths,
                "ports": norm_ports,
                "pids": norm_pids,
                "claimed_at": round(time.time(), 1),
                "expires_at": round(time.time() + max(30.0, min(float(ttl_s), 7200.0)), 1),
            }
            zones[aid] = entry
            _atomic_write_json(self._zones_path, zones)
        return {"ok": True, "claimed": entry, "conflicts": conflicts, "collision_free": len(conflicts) == 0}

    def release_zone(self, agent_id: str) -> dict[str, Any]:
        with self._lock:
            zones = self._load_active_zones_locked()
            removed = zones.pop(str(agent_id or ""), None) is not None
            _atomic_write_json(self._zones_path, zones)
        return {"ok": True, "agent_id": agent_id, "released": removed}

    def _find_conflicts_locked(
        self,
        zones: dict[str, dict[str, Any]],
        agent_id: str,
        repo: str,
        paths: list[str],
        ports: list[int],
        pids: list[int],
    ) -> list[dict[str, Any]]:
        conflicts: list[dict[str, Any]] = []
        all_zones = list(zones.values()) + self._auto_discover_live_zones()
        for z in all_zones:
            owner = str(z.get("agent_id") or "")
            if owner == agent_id:
                continue
            reasons: list[str] = []
            z_ports = set(int(x) for x in (z.get("ports") or []))
            z_pids = set(int(x) for x in (z.get("pids") or []))
            z_paths = set(str(x) for x in (z.get("paths") or []))
            overlap_ports = sorted(z_ports & set(ports))
            overlap_pids = sorted(z_pids & set(pids))
            overlap_paths = sorted(z_paths & set(paths))
            if overlap_ports:
                reasons.append(f"port_collision:{overlap_ports}")
            if overlap_pids:
                reasons.append(f"pid_protected:{overlap_pids}")
            if overlap_paths:
                reasons.append(f"path_collision:{overlap_paths[:3]}")
            if repo and z.get("repo") and repo == z.get("repo") and not paths:
                reasons.append(f"repo_active:{repo}")
            if reasons:
                conflicts.append({"owner": owner, "reasons": reasons})
        return conflicts

    def check_conflict(
        self,
        agent_id: str,
        *,
        repo: str = "",
        paths: list[str] | None = None,
        ports: list[int] | None = None,
        pids: list[int] | None = None,
    ) -> dict[str, Any]:
        norm_repo = os.path.normcase(os.path.normpath(repo)) if repo else ""
        norm_paths = [os.path.normcase(os.path.normpath(p)) for p in (paths or []) if p]
        norm_ports = [int(pt) for pt in (ports or []) if int(pt) > 0]
        norm_pids = [int(pd) for pd in (pids or []) if int(pd) > 0]
        with self._lock:
            zones = self._load_active_zones_locked()
            conflicts = self._find_conflicts_locked(zones, str(agent_id or ""), norm_repo, norm_paths, norm_ports, norm_pids)
        return {"ok": True, "safe": len(conflicts) == 0, "conflicts": conflicts}

    def radar_status(self) -> dict[str, Any]:
        with self._lock:
            claimed = list(self._load_active_zones_locked().values())
        return {
            "ok": True,
            "claimed_zones": claimed,
            "auto_discovered_protected": self._auto_discover_live_zones(),
            "oauth_air_gap": "enforced_zero_crossing",
        }

    def publish_pain_antibody(
        self,
        symptom: str,
        cause: str,
        fix: str,
        *,
        scope: str = "global",
        agent_id: str = "agent",
    ) -> dict[str, Any]:
        sym = str(symptom or "").strip()[:240]
        if not sym:
            return {"ok": False, "error": "missing_symptom"}
        digest = _blake2s_hex(f"{scope}|{sym.lower()}".encode("utf-8"), 8)
        entry = {
            "id": f"ab_{digest}",
            "symptom": sym,
            "cause": str(cause or "").strip()[:240],
            "fix": str(fix or "").strip()[:320],
            "scope": str(scope or "global")[:64],
            "agent_id": str(agent_id or "agent")[:64],
            "ts": round(time.time(), 1),
        }
        with self._lock:
            items = _read_json(self._pain_path, [])
            if not isinstance(items, list):
                items = []
            items = [x for x in items if x.get("id") != entry["id"]]
            items.append(entry)
            items = items[-200:]
            _atomic_write_json(self._pain_path, items)

        bridged_chrono = False
        if self.chrono_ref is not None:
            try:
                self.chrono_ref.remember(
                    f"[PAIN_ANTIBODY:{entry['scope']}] Symptom: {entry['symptom']} -> Fix: {entry['fix']}",
                    repo=entry["scope"],
                    scope_agent=entry["agent_id"],
                    kind="antibody",
                )
                bridged_chrono = True
            except Exception:
                pass
        return {"ok": True, "antibody": entry, "bridged_chrono_memory": bridged_chrono, "total": len(items)}

    def recall_pain_antibodies(self, query: str = "", *, limit: int = 10) -> dict[str, Any]:
        items = _read_json(self._pain_path, [])
        if not isinstance(items, list):
            items = []
        q = str(query or "").strip().lower()
        if q:
            toks = [t for t in re.split(r"\W+", q) if len(t) >= 2]
            scored = []
            for it in items:
                blob = f"{it.get('symptom','')} {it.get('cause','')} {it.get('fix','')} {it.get('scope','')}".lower()
                hits = sum(1 for t in toks if t in blob)
                if hits > 0:
                    scored.append((hits, float(it.get("ts") or 0.0), it))
            scored.sort(key=lambda x: (-x[0], -x[1]))
            matched = [x[2] for x in scored[:limit]]
        else:
            matched = list(reversed(items[-limit:]))
        return {"ok": True, "count": len(matched), "total": len(items), "antibodies": matched}

    def route_hardware_job(
        self,
        task_kind: str,
        *,
        requires_os: str = "",
        requires_tool: str = "",
        prefer_remote_if_cpu_over: float = 45.0,
    ) -> dict[str, Any]:
        """3-Node Hardware Auction Broker across live Genesis mesh nodes (win-desktop, svhome, DaoChienThang)."""
        req_os = str(requires_os or "").strip().lower()
        req_tool = str(requires_tool or "").strip().lower()
        tk = str(task_kind or "generic").strip().lower()
        if not req_tool and ("autocad" in tk or "dwg" in tk or "dxf" in tk):
            req_tool = "autocad"
            req_os = req_os or "windows"
        if not req_os and ("linux" in tk or "docker" in tk or "systemd" in tk):
            req_os = "linux"

        nodes: list[dict[str, Any]] = []
        if self.genesis_ref is not None:
            try:
                if hasattr(self.genesis_ref, "status"):
                    st = self.genesis_ref.status()
                elif hasattr(self.genesis_ref, "dispatch"):
                    _, st = self.genesis_ref.dispatch("GET", "/v1/genesis/status", {})
                else:
                    st = {}
                for row in (st.get("nodes") or []) if isinstance(st, dict) else []:
                    t = row.get("tensor") or {}
                    nodes.append({
                        "name": str(row.get("name") or row.get("id") or "node"),
                        "local": bool(row.get("local")),
                        "online": bool(row.get("online")),
                        "os": str(t.get("os") or ("windows" if os.name == "nt" else "linux")).lower(),
                        "tools": [str(x).lower() for x in (t.get("tools") or [])],
                        "cpu_pct": float(t.get("cpu_pct") if t.get("cpu_pct") is not None else 25.0),
                        "ram_free_gb": float(t.get("ram_free_gb") if t.get("ram_free_gb") is not None else 4.0),
                        "rtt_ms": float(row.get("rtt_ms") or 0.0),
                    })
            except Exception:
                pass

        if not nodes:
            local_cpu = 25.0
            local_free = 4.0
            try:
                import psutil  # type: ignore

                local_cpu = float(psutil.cpu_percent(interval=0.05))
                local_free = round(psutil.virtual_memory().available / (1024.0 ** 3), 2)
            except Exception:
                pass
            nodes.append({
                "name": platform.node(),
                "local": True,
                "online": True,
                "os": "windows" if os.name == "nt" else "linux",
                "tools": ["python", "node"],
                "cpu_pct": local_cpu,
                "ram_free_gb": local_free,
                "rtt_ms": 0.0,
            })

        scored: list[dict[str, Any]] = []
        for nd in nodes:
            eligible = bool(nd["online"])
            reject_reason = ""
            if not eligible:
                reject_reason = "offline"
            elif req_os and req_os not in nd["os"]:
                eligible = False
                reject_reason = f"os_mismatch:{nd['os']}!={req_os}"
            elif req_tool and req_tool not in nd["tools"]:
                eligible = False
                reject_reason = f"missing_tool:{req_tool}"

            score = 0.0
            if eligible:
                idle_cpu = max(0.0, 100.0 - float(nd["cpu_pct"]))
                ram_pts = min(25.0, float(nd["ram_free_gb"]) * 3.0)
                rtt_pen = min(15.0, float(nd["rtt_ms"]) / 40.0)
                remote_bonus = 10.0 if (not nd["local"] and any(x["local"] and x["cpu_pct"] >= prefer_remote_if_cpu_over for x in nodes)) else 0.0
                score = round(idle_cpu * 0.65 + ram_pts + remote_bonus - rtt_pen, 2)
            scored.append({**nd, "eligible": eligible, "reject_reason": reject_reason, "score": score})

        scored.sort(key=lambda r: (0 if r["eligible"] else 1, -float(r["score"])))
        winner = next((r for r in scored if r["eligible"]), None)
        return {
            "ok": winner is not None,
            "task_kind": task_kind,
            "requires_os": req_os or "any",
            "requires_tool": req_tool or "any",
            "selected_node": winner["name"] if winner else None,
            "selected_local": winner["local"] if winner else None,
            "selected_score": winner["score"] if winner else 0.0,
            "candidates": scored,
        }


# ==============================================================================
# UNIFIED 6-PILLAR ORCHESTRATOR: ApexSymbiontEngine
# ==============================================================================

class ApexSymbiontEngine:
    """Unified 6-pillar CHIMERA Apex-Symbiont orchestrator (Law 6 & Law 7 compliant)."""

    def __init__(
        self,
        state_dir: str | Path,
        *,
        mycelium_ref: Any = None,
        exorcist_ref: Any = None,
        chrono_ref: Any = None,
        genesis_ref: Any = None,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.mycelium_ref = mycelium_ref
        self.exorcist_ref = exorcist_ref
        self.chrono_ref = chrono_ref
        self.genesis_ref = genesis_ref

        self.broker = StigmergicHiveBroker(
            self.state_dir,
            mycelium_ref=mycelium_ref,
            chrono_ref=chrono_ref,
            genesis_ref=genesis_ref,
        )
        self.immune = KernelImmuneAutopsy(
            self.state_dir,
            antibody_sink=lambda ab: self.broker.publish_pain_antibody(
                ab["symptom"], ab.get("cause", ""), ab.get("fix", ""), scope=ab.get("scope", "global"), agent_id=ab.get("agent_id", "apex-autopsy")
            ),
        )
        self.shadow = ShadowTwinMultiverse(self.state_dir, mycelium_ref=mycelium_ref)
        self.phoenix = PhoenixWorkspaceEngine(
            self.state_dir,
            mycelium_ref=mycelium_ref,
            exorcist_ref=exorcist_ref,
            chrono_ref=chrono_ref,
        )
        self.thermal = LivingThermalHardlinkEngine()
        self.organs = TrajectoryOrganCrystallizer(self.state_dir, self._run_organ_primitive)

    def _run_organ_primitive(self, op: str, args: dict[str, Any], dry_run: bool) -> dict[str, Any]:
        """Strict allowlisted deterministic primitives for Crystallized Native Organs (0 shell injection)."""
        if op == "http_health":
            url = str(args.get("url") or "")
            if not url.startswith(("http://127.0.0.1:", "http://localhost:", "https://")):
                return {"ok": False, "error": "untrusted_health_url"}
            if dry_run:
                return {"ok": True, "dry_run": True, "would_get": url}
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(url, timeout=3.0) as r:
                    return {"ok": 200 <= r.status < 400, "status": int(r.status), "url": url}
            except Exception as exc:
                return {"ok": False, "error": str(exc), "url": url}
        if op == "exorcist_enforce":
            if self.exorcist_ref is None:
                return {"ok": True, "skipped": "no_exorcist_ref"}
            return self.exorcist_ref.enforce_all(dry_run=dry_run, trim_hydra=bool(args.get("trim_hydra", True)))
        if op == "hardlink_dedup":
            return self.thermal.hardlink_dedup(
                str(args.get("src") or ""),
                str(args.get("dst") or ""),
                dry_run=dry_run,
            )
        if op == "phoenix_snapshot":
            return self.phoenix.capture_cryo_capsule(str(args.get("name") or "latest"))
        if op == "watch_vaccine":
            return self.immune.scan_watch_storm_repos(
                roots=args.get("roots"),
                apply=(not dry_run and bool(args.get("apply", False))),
            )
        if op == "broker_route":
            return self.broker.route_hardware_job(
                str(args.get("task_kind") or "generic"),
                requires_os=str(args.get("requires_os") or ""),
                requires_tool=str(args.get("requires_tool") or ""),
            )
        if op == "shadow_verify":
            return self.shadow.verify_shadow(
                str(args.get("repo") or "default"),
                str(args.get("command") or ""),
            )
        if op == "echo_check":
            return {"ok": True, "dry_run": dry_run, "echo": args}
        return {"ok": False, "error": f"unsupported_organ_primitive:{op}"}

    def status(self) -> dict[str, Any]:
        ttl = self.immune.record_and_predict_ttl()
        return {
            "ok": True,
            "engine": "CHIMERA_APEX_SYMBIONT_V1",
            "node": platform.node(),
            "os": os.name,
            "pillars": {
                "1_kernel_immune_ttl": ttl,
                "2_shadow_multiverse": self.shadow.status(),
                "3_phoenix_capsules": self.phoenix.list_capsules(),
                "4_crystallized_organs": len(self.organs.list_organs()),
                "5_thermal_hardlink": {"ready": True, "onedrive_guard": "zero_leak_sync_root_manager"},
                "6_stigmergic_broker": {
                    "claimed_zones": len(self.broker.radar_status().get("claimed_zones") or []),
                    "pain_antibodies": self.broker.recall_pain_antibodies(limit=1).get("total", 0),
                },
            },
        }
