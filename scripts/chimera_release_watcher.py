#!/usr/bin/env python3
"""OS-Supervisor Release Convergence Watcher for CHIMERA (Linux systemd.path & Windows).

Reads `DESIRED_RELEASE.json`, verifies the staged release tree, updates the OS
service working directory, precompiles `.pyc`, resolves drop-in/ScheduledTask
hazards, restarts the daemon cleanly, validates `/.well-known/chimera.json`
(Law 7 RSS < 80 MiB + Windows Session parity) + `POST /mcp` (exact 6 tools)
via proxy-immune loopback requests, and AUTOMATICALLY rolls back to
`rollback_epoch` on health failure.

Run via `systemd --user` (`chimera-release-watcher.path`) on Linux or Task
Scheduler on Windows. Use `--audit-only` for read-only pre-flight verification.
"""

from __future__ import annotations

import argparse
import compileall
import ctypes
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

_MANAGED_DROPIN_NAME = "zz-workstation-active-release.conf"
_COMPACT_INDEX_DROPIN_NAME = "98-compact-index.conf"
_COMPACT_INDEX_DROPIN_CONTENT = "[Service]\nEnvironment=CHIMERA_COMPACT_INDEX_CACHE=1\n"
_EXPECTED_MCP_TOOLS = 6
_MAX_DAEMON_RSS_MIB = 80.0
_DEFAULT_SOAK_TASK_NAME = "ChimeraSoakMonitor24h"
_DEFAULT_SOAK_INTERVAL = 120
_DEFAULT_SOAK_PEER = "svhome"
_WORKING_DIR_RE = re.compile(r"^\s*WorkingDirectory\s*=\s*(.*)$")
_ENVIRONMENT_RE = re.compile(r"^\s*Environment\s*=\s*(.*)$")
_COMPACT_INDEX_TOKEN_RE = re.compile(r'(?:^|[\s"\'])CHIMERA_COMPACT_INDEX_CACHE=([^\s"\']+)')
_SOAK_OUT_ARG_RE = re.compile(r'--out\s+(?:"([^"]+)"|(\S+))')


def _is_windows() -> bool:
    return os.name == "nt"


def _default_releases_root() -> Path:
    env_override = os.environ.get("CHIMERA_RELEASES_ROOT", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    if _is_windows():
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(local_app) / "chimera" / "releases"
    xdg_data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg_data) / "chimera" / "releases"


def _default_linux_dropin_dir() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / "chimera-hyper-daemon.service.d"


def _loopback_opener() -> urllib.request.OpenerDirector:
    """Return a URL opener that ignores HTTP_PROXY/HTTPS_PROXY for loopback probes."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _atomic_write_text(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{time.time_ns()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)


def _extract_rss_mib(well_known: dict[str, Any]) -> float | None:
    zw = well_known.get("zero_weight")
    if isinstance(zw, dict) and zw.get("daemon_ram_mb") is not None:
        try:
            return float(zw["daemon_ram_mb"])
        except (TypeError, ValueError):
            pass
    if well_known.get("rss_mib") is not None:
        try:
            return float(well_known["rss_mib"])
        except (TypeError, ValueError):
            pass
    return None


def _windows_pid_session_id(pid: int | None) -> int | None:
    if os.name != "nt" or pid is None:
        return None
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return None
    if pid_int <= 0:
        return None
    try:
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        kernel.ProcessIdToSessionId.restype = wintypes.BOOL
        sid = wintypes.DWORD(0)
        if kernel.ProcessIdToSessionId(wintypes.DWORD(pid_int), ctypes.byref(sid)):
            return int(sid.value)
    except Exception:
        return None
    return None


def _get_gpu_reservation_diagnostics() -> dict[str, Any]:
    if os.name != "nt":
        return {
            "supported": False,
            "reserved": False,
            "local_reserved": False,
            "global_reserved": False,
            "session_id": None,
        }
    try:
        from chimera_tp.platform.gpu_reservation import reservation_diagnostics

        return dict(reservation_diagnostics())
    except Exception:
        repo_root = Path(__file__).resolve().parents[1]
        if (repo_root / "chimera_tp").is_dir() and str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
            try:
                from chimera_tp.platform.gpu_reservation import reservation_diagnostics

                return dict(reservation_diagnostics())
            except Exception:
                pass
    caller_sid = _windows_pid_session_id(os.getpid())
    return {
        "supported": True,
        "reserved": False,
        "local_reserved": False,
        "global_reserved": False,
        "session_id": caller_sid,
    }


def _windows_session_parity(daemon_pid: int | None) -> dict[str, Any]:
    if os.name != "nt":
        return {
            "supported": False,
            "session_id": None,
            "caller_session_id": None,
            "daemon_session_id": None,
            "same_session": None,
            "gpu_reservation": None,
        }
    diag = _get_gpu_reservation_diagnostics()
    caller_sid = diag.get("session_id")
    if caller_sid is None:
        caller_sid = _windows_pid_session_id(os.getpid())
    daemon_sid = _windows_pid_session_id(daemon_pid)
    same_session: bool | None = None
    if caller_sid is not None and daemon_sid is not None:
        same_session = int(caller_sid) == int(daemon_sid)
    return {
        "supported": True,
        "session_id": daemon_sid if daemon_sid is not None else caller_sid,
        "caller_session_id": caller_sid,
        "daemon_session_id": daemon_sid,
        "same_session": same_session,
        "gpu_reservation": diag,
    }


def _probe_health_once(
    anchor_url: str,
    expected_epoch: str,
    *,
    request_timeout_s: float = 2.5,
    max_rss_mib: float = _MAX_DAEMON_RSS_MIB,
    expected_mcp_tools: int = _EXPECTED_MCP_TOOLS,
) -> tuple[bool, dict[str, Any]]:
    base = anchor_url.rstrip("/")
    opener = _loopback_opener()
    with opener.open(f"{base}/.well-known/chimera.json", timeout=request_timeout_s) as r:
        wk = _strict_object(r.read().decode("utf-8"))
    rt_dir = str(wk.get("runtime_source_dir") or "")
    mcp_req = urllib.request.Request(
        f"{base}/mcp",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(mcp_req, timeout=request_timeout_s) as mr:
        md = _strict_object(mr.read().decode("utf-8"))
    listing = (md.get("result") or {}).get("tools")
    tools_n = len(listing) if isinstance(listing, list) and not md.get("error") else 0
    rss_mib = _extract_rss_mib(wk)
    pid = wk.get("pid")

    # Epochs are directory names. A substring match accepts v4 for v44.
    live_epoch = rt_dir.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    epoch_ok = live_epoch == expected_epoch if expected_epoch else bool(live_epoch)
    mcp_tools_ok = tools_n == int(expected_mcp_tools)
    rss_ok = rss_mib is not None and 0 < rss_mib < float(max_rss_mib)

    failures: list[str] = []
    if wk.get("ok", True) is not True:
        failures.append("beacon_unhealthy")
    if not epoch_ok:
        failures.append(f"epoch_mismatch:{expected_epoch}")
    if not mcp_tools_ok:
        failures.append(f"mcp_tools_ne_{expected_mcp_tools}:{tools_n}")
    if not rss_ok:
        failures.append("rss_unavailable" if not rss_mib else f"rss_mib_exceeds_budget:{rss_mib}>={max_rss_mib}")

    info: dict[str, Any] = {
        "pid": pid,
        "beacon_ok": wk.get("ok") is True,
        "runtime_source_dir": rt_dir,
        "mcp_tools": tools_n,
        "mcp_tools_ok": mcp_tools_ok,
        "rss_mib": rss_mib,
        "rss_ok": rss_ok,
        "epoch_ok": epoch_ok,
    }
    if os.name == "nt":
        parity = _windows_session_parity(pid)
        info["session_id"] = parity["session_id"]
        info["caller_session_id"] = parity["caller_session_id"]
        info["daemon_session_id"] = parity["daemon_session_id"]
        info["same_session"] = parity["same_session"]
        info["gpu_reservation"] = parity["gpu_reservation"]
    if failures:
        info["gate_failures"] = failures
    return not failures, info


def _probe_health(
    anchor_url: str,
    expected_epoch: str,
    timeout_s: float = 12.0,
    *,
    max_rss_mib: float = _MAX_DAEMON_RSS_MIB,
    expected_mcp_tools: int = _EXPECTED_MCP_TOOLS,
    poll_interval_s: float = 0.75,
) -> tuple[bool, dict[str, Any]]:
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    last_info: dict[str, Any] = {}
    attempts = 0
    while True:
        attempts += 1
        try:
            ok, last_info = _probe_health_once(
                anchor_url,
                expected_epoch,
                max_rss_mib=max_rss_mib,
                expected_mcp_tools=expected_mcp_tools,
            )
            if ok:
                return True, last_info
        except Exception as exc:
            last_info = {"error": str(exc)}
        now = time.monotonic()
        if now >= deadline:
            break
        time.sleep(min(float(poll_interval_s), max(0.01, deadline - now)))
    return False, last_info


def audit_linux_systemd_dropins(
    dropin_dir: Path | str,
    managed_name: str = _MANAGED_DROPIN_NAME,
) -> dict[str, Any]:
    """Audit systemd user drop-ins for later-sorting WorkingDirectory conflicts & compact index cache."""
    d_path = Path(dropin_dir)
    if not d_path.is_dir():
        return {
            "ok": True,
            "dropin_dir": str(d_path),
            "exists": False,
            "managed_name": managed_name,
            "conf_files": [],
            "conflicting_working_dir_dropins": [],
            "conflicting_details": [],
            "compact_index_cache_configured": False,
            "compact_index_cache_files": [],
            "effective_working_directory": None,
            "effective_working_directory_file": None,
            "clean": False,
        }

    conf_paths = sorted(
        (p for p in d_path.iterdir() if p.is_file() and p.name.endswith(".conf")),
        key=lambda p: p.name,
    )
    conf_files = [p.name for p in conf_paths]
    conflicts: list[str] = []
    conflict_details: list[dict[str, str]] = []
    compact_files: list[str] = []
    compact_effective: str | None = None
    effective_wd: str | None = None
    effective_wd_file: str | None = None

    for fp in conf_paths:
        try:
            lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        file_wd: str | None = None
        for raw_line in lines:
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#") or stripped.startswith(";"):
                continue
            m_wd = _WORKING_DIR_RE.match(stripped)
            if m_wd:
                file_wd = m_wd.group(1).strip()
                effective_wd = file_wd
                effective_wd_file = fp.name
                continue
            m_env = _ENVIRONMENT_RE.match(stripped)
            if m_env:
                for tok in _COMPACT_INDEX_TOKEN_RE.finditer(m_env.group(1)):
                    val = tok.group(1).strip()
                    compact_effective = val
                    if val == "1" and fp.name not in compact_files:
                        compact_files.append(fp.name)
        if file_wd is not None and fp.name > managed_name:
            conflicts.append(fp.name)
            conflict_details.append({"name": fp.name, "path": str(fp), "working_directory": file_wd})

    compact_configured = compact_effective == "1"
    return {
        "ok": True,
        "dropin_dir": str(d_path),
        "exists": True,
        "managed_name": managed_name,
        "conf_files": conf_files,
        "conflicting_working_dir_dropins": conflicts,
        "conflicting_details": conflict_details,
        "compact_index_cache_configured": compact_configured,
        "compact_index_cache_files": compact_files,
        "effective_working_directory": effective_wd,
        "effective_working_directory_file": effective_wd_file,
        "clean": (len(conflicts) == 0) and compact_configured,
    }


def _precompile_release(rel_dir: Path) -> bool:
    pkg_dir = rel_dir / "chimera_tp"
    ok = bool(compileall.compile_dir(str(pkg_dir), quiet=1))
    genesis_py = rel_dir / "chimera_genesis.py"
    if genesis_py.is_file():
        ok = bool(compileall.compile_file(str(genesis_py), quiet=1)) and ok
    return ok


def _apply_linux_systemd(
    rel_dir: Path,
    dropin_dir: Path | None = None,
    *,
    managed_name: str = _MANAGED_DROPIN_NAME,
    run_systemctl: bool = True,
) -> dict[str, Any]:
    precompiled = _precompile_release(rel_dir)
    if not precompiled:
        raise RuntimeError(f"Precompile failed for release: {rel_dir}")

    d_dir = Path(dropin_dir) if dropin_dir is not None else _default_linux_dropin_dir()
    d_dir.mkdir(parents=True, exist_ok=True)
    audit = audit_linux_systemd_dropins(d_dir, managed_name=managed_name)

    compact_written = False
    if not audit["compact_index_cache_configured"]:
        _atomic_write_text(d_dir / _COMPACT_INDEX_DROPIN_NAME, _COMPACT_INDEX_DROPIN_CONTENT)
        compact_written = True

    superseded: list[dict[str, str]] = []
    for conflict_name in audit["conflicting_working_dir_dropins"]:
        src = d_dir / conflict_name
        dst = d_dir / f"{conflict_name}.superseded_by_watcher"
        if src.is_file():
            os.replace(src, dst)
            superseded.append({"original": conflict_name, "renamed_to": dst.name})

    _atomic_write_text(d_dir / managed_name, f"[Service]\nWorkingDirectory={rel_dir.as_posix()}\n")

    if run_systemctl:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "restart", "chimera-hyper-daemon.service"], check=True)

    return {
        "ok": True,
        "platform": "linux_systemd",
        "rel_dir": rel_dir.as_posix(),
        "dropin_dir": str(d_dir),
        "managed_dropin": managed_name,
        "precompiled": precompiled,
        "compact_index_written": compact_written,
        "compact_index_file": (
            _COMPACT_INDEX_DROPIN_NAME
            if compact_written
            else (audit["compact_index_cache_files"][-1] if audit["compact_index_cache_files"] else None)
        ),
        "superseded_dropins": superseded,
    }


def _ps_single_quote(value: str) -> str:
    s = str(value)
    if any(ch in s for ch in ("\x00", "\r", "\n")):
        raise ValueError(f"Unsafe control character in PowerShell literal: {s!r}")
    return "'" + s.replace("'", "''") + "'"


def _build_windows_schtask_script(
    rel_dir: Path | str,
    task_name: str = "ChimeraHyperDashboard",
    *,
    port: int = 9780,
) -> str:
    if not str(task_name or "").strip():
        raise ValueError("task_name must be non-empty")
    port_int = int(port)
    if not (1 <= port_int <= 65535):
        raise ValueError(f"Invalid TCP port: {port!r}")
    task_lit = _ps_single_quote(str(task_name))
    dir_lit = _ps_single_quote(str(rel_dir))
    return (
        "$ErrorActionPreference = 'Stop'; "
        f"$taskName = {task_lit}; "
        f"$workDir = {dir_lit}; "
        f"$port = {port_int}; "
        "$t = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop; "
        "$a = $t.Actions[0]; "
        "if ([string]::IsNullOrEmpty($a.Arguments)) { "
        "$na = New-ScheduledTaskAction -Execute $a.Execute -WorkingDirectory $workDir "
        "} else { "
        "$na = New-ScheduledTaskAction -Execute $a.Execute -Argument $a.Arguments -WorkingDirectory $workDir "
        "}; "
        "$s = $t.Settings; "
        "$s.ExecutionTimeLimit = 'PT0S'; "
        "Set-ScheduledTask -TaskName $taskName -Action $na -Settings $s | Out-Null; "
        "$conns = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue); "
        "if ($conns.Count -gt 0) { "
        "$ownerPids = @($conns | Select-Object -ExpandProperty OwningProcess -Unique | Where-Object { $_ -gt 0 }); "
        "foreach ($ownerPid in $ownerPids) { Stop-Process -Id $ownerPid -Force -ErrorAction SilentlyContinue }; "
        "if ($ownerPids.Count -gt 0) { Wait-Process -Id $ownerPids -Timeout 5 -ErrorAction SilentlyContinue } "
        "}; "
        "$deadline = [DateTime]::UtcNow.AddSeconds(6); "
        "while ([DateTime]::UtcNow -lt $deadline) { "
        "$left = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue); "
        "if ($left.Count -eq 0) { break }; "
        "Start-Sleep -Milliseconds 200 "
        "}; "
        "if (@(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue).Count -gt 0) { "
        "throw ('Port ' + $port + ' still listening after owner shutdown') "
        "}; "
        "Start-ScheduledTask -TaskName $taskName"
    )


def _apply_windows_schtask(
    rel_dir: Path,
    task_name: str = "ChimeraHyperDashboard",
    *,
    port: int = 9780,
) -> dict[str, Any]:
    precompiled = _precompile_release(rel_dir)
    if not precompiled:
        raise RuntimeError(f"Precompile failed for release: {rel_dir}")
    ps = _build_windows_schtask_script(rel_dir, task_name, port=port)
    creation_flags = 0x08000000 if os.name == "nt" else 0
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
        check=True,
        creationflags=creation_flags,
    )
    return {
        "ok": True,
        "platform": "windows_schtask",
        "rel_dir": str(rel_dir),
        "task_name": task_name,
        "port": int(port),
        "execution_time_limit": "PT0S",
        "preserves_interactive_principal": True,
        "precompiled": precompiled,
        "superseded_dropins": [],
    }


def audit_windows_schtask(task_name: str = "ChimeraHyperDashboard", timeout_s: float = 8.0) -> dict[str, Any]:
    """Read-only audit of Windows ScheduledTask logon type & ExecutionTimeLimit."""
    if os.name != "nt":
        return {"ok": True, "supported": False, "task_name": task_name}
    task_lit = _ps_single_quote(task_name)
    ps = (
        f"$t = Get-ScheduledTask -TaskName {task_lit} -TaskPath '\\' -ErrorAction Stop; "
        "$a = $t.Actions[0]; "
        "$engines = @(); $started = $null; "
        "try { "
        "  $s = New-Object -ComObject 'Schedule.Service' -ErrorAction Stop; $s.Connect(); "
        "  $r = $s.GetFolder('\\').GetTask($t.TaskName); "
        "  $engines = @($r.GetInstances(0) | ForEach-Object { [int]$_.EnginePID }); "
        "  $started = ([DateTimeOffset]$r.LastRunTime).ToUnixTimeMilliseconds() "
        "} catch { $engines = @(); $started = $null }; "
        "[pscustomobject]@{"
        "task_name = [string]$t.TaskName; "
        "state = [string]$t.State; "
        "action_count = @($t.Actions).Count; engine_pids = $engines; last_run_ms = $started; "
        "logon_type = [string]$t.Principal.LogonType; "
        "user_id = [string]$t.Principal.UserId; "
        "execution_time_limit = [string]$t.Settings.ExecutionTimeLimit; "
        "working_directory = [string]$a.WorkingDirectory; "
        "execute = [string]$a.Execute; "
        "arguments = [string]$a.Arguments"
        "} | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=max(2.0, float(timeout_s)),
            creationflags=0x08000000,
        )
        if proc.returncode != 0:
            return {
                "ok": False,
                "supported": True,
                "task_name": task_name,
                "error": (proc.stderr or proc.stdout or "query_failed").strip()[-400:],
            }
        data = json.loads((proc.stdout or "{}").strip())
    except Exception as exc:
        return {"ok": False, "supported": True, "task_name": task_name, "error": str(exc)}

    logon_type = str(data.get("logon_type") or "")
    exec_limit = str(data.get("execution_time_limit") or "")
    interactive = logon_type.lower() == "interactive"
    unlimited = exec_limit in ("PT0S", "")
    warnings: list[str] = []
    if not interactive:
        warnings.append(f"logon_type_not_interactive:{logon_type}")
    if not unlimited:
        warnings.append(f"execution_time_limit_capped:{exec_limit}")
    return {
        "ok": True,
        "supported": True,
        "task_name": data.get("task_name") or task_name,
        "state": data.get("state"),
        "logon_type": logon_type,
        "user_id": data.get("user_id"),
        "execution_time_limit": exec_limit,
        "working_directory": data.get("working_directory"),
        "execute": data.get("execute"),
        "arguments": data.get("arguments"),
        "action_count": data.get("action_count"),
        "engine_pids": data.get("engine_pids"),
        "last_run_ms": data.get("last_run_ms"),
        "interactive_logon": interactive,
        "unlimited_execution_time": unlimited,
        "warnings": warnings,
        "clean": interactive and unlimited,
    }


def _load_sibling_script(module_name: str) -> Any:
    """Load a sibling module from scripts/ reliably even under isolated Python (-I)."""
    existing = sys.modules.get(module_name)
    if existing is not None:
        return existing
    script_path = Path(__file__).resolve().parent / f"{module_name}.py"
    if not script_path.is_file():
        raise FileNotFoundError(f"Sibling script not found: {script_path}")
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load sibling script: {script_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _select_soak_python(python_exe: Path | str | None = None) -> Path:
    """Prefer windowless pythonw.exe on Windows so 24h soak never flashes a console."""
    candidate = Path(python_exe) if python_exe is not None else Path(sys.executable)
    if _is_windows() and candidate.name.lower() == "python.exe":
        pyw = candidate.with_name("pythonw.exe")
        if pyw.is_file():
            return pyw
    return candidate


def _extract_soak_out_path(arguments: str) -> Path | None:
    if not arguments:
        return None
    m = _SOAK_OUT_ARG_RE.search(arguments)
    if not m:
        return None
    raw = (m.group(1) or m.group(2) or "").strip()
    return Path(raw) if raw else None


def _read_soak_summary(report_path: Path) -> dict[str, Any] | None:
    if not report_path.is_file():
        return None
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if data.get("schema") != "chimera.live-daemon-soak/1":
        return None
    max_bytes = data.get("maximum_bytes") or {}
    peak_mib = {
        k: round(float(v) / (1024 ** 2), 2)
        for k, v in max_bytes.items()
        if isinstance(v, (int, float))
    }
    return {
        "report_path": str(report_path),
        "release": data.get("release"),
        "state": data.get("state"),
        "samples": data.get("samples"),
        "source_checks": data.get("source_checks"),
        "missed": data.get("missed"),
        "observed_seconds": data.get("observed_seconds"),
        "required_seconds": data.get("required_seconds"),
        "expected_pids": data.get("expected_pids"),
        "peak_mib": peak_mib,
        "updated_utc": data.get("updated_utc"),
        "started_utc": data.get("started_utc"),
        "rollout_receipt": data.get("rollout_receipt"),
        "reason": data.get("reason"),
    }


def _soak_report_is_fresh_for_pids(
    report_path: Path,
    *,
    epoch: str,
    windows_pid: int,
    linux_pid: int,
    interval: int,
    now_utc: datetime | None = None,
) -> bool:
    if not report_path.is_file():
        return False
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    if (
        data.get("schema") != "chimera.live-daemon-soak/1"
        or data.get("state") != "running"
        or data.get("release") != epoch
    ):
        return False
    expected = data.get("expected_pids")
    if expected != {"win-desktop": int(windows_pid), "svhome": int(linux_pid)}:
        return False
    stamp_raw = data.get("updated_utc") or data.get("started_utc")
    if not isinstance(stamp_raw, str) or not stamp_raw:
        return False
    try:
        stamp = datetime.fromisoformat(stamp_raw)
        if stamp.utcoffset() is None:
            return False
        now = now_utc or datetime.now(timezone.utc)
        age = (now.astimezone(timezone.utc) - stamp.astimezone(timezone.utc)).total_seconds()
    except Exception:
        return False
    deadline = 2 * int(interval) + 20
    return -5.0 <= age <= float(deadline)


def _read_git_metadata(repo_root: Path) -> dict[str, str] | None:
    if not (repo_root / ".git").exists():
        return None
    flags = 0x08000000 if os.name == "nt" else 0
    try:
        branch = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=4,
            check=True,
            creationflags=flags,
        ).stdout.strip()
        head = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=4,
            check=True,
            creationflags=flags,
        ).stdout.strip()
        return {"branch": branch, "head": head}
    except Exception:
        return None


def build_workstation_rollout_receipt(
    epoch: str,
    out_path: Path | None = None,
    *,
    peer: str = _DEFAULT_SOAK_PEER,
    mode: str = "two-node-full-active-production",
    rollback_epoch: str = "",
    strict_root_match: bool = True,
    extra_metadata: dict[str, Any] | None = None,
    parity_mod: Any | None = None,
    budget_mod: Any | None = None,
    precomputed_readings: tuple[dict[str, Any], str] | None = None,
) -> dict[str, Any]:
    """Build (and optionally persist) a canonical chimera.workstation-rollout/1 receipt."""
    clean_epoch = str(epoch or "").strip()
    if not clean_epoch:
        raise ValueError("epoch must be non-empty")

    parity = parity_mod if parity_mod is not None else _load_sibling_script("verify_node_source_parity")
    if precomputed_readings is not None:
        live, route = precomputed_readings
    else:
        budget = budget_mod if budget_mod is not None else _load_sibling_script("monitor_daemon_budget")
        live, route = budget.readings()
    win_live = live["win-desktop"]
    linux_live = live["svhome"]

    windows_root = Path(parity.windows_runtime_root(win_live["pid"]))
    linux = parity.read_peer(peer)

    if linux.get("node") != "svhome":
        raise ValueError(f"Unexpected peer node identity: {linux.get('node')!r}")
    if linux.get("pid") != linux_live["pid"]:
        raise ValueError(
            f"svhome PID mismatch between beacon ({linux_live['pid']}) and SSH probe ({linux.get('pid')})"
        )

    linux_root = str(linux.get("root") or "")
    if strict_root_match:
        if clean_epoch not in str(windows_root):
            raise ValueError(f"win-desktop serving root {windows_root} does not match release {clean_epoch!r}")
        if clean_epoch not in linux_root:
            raise ValueError(f"svhome serving root {linux_root} does not match release {clean_epoch!r}")

    win_files = parity.inventory(windows_root)
    linux_files = linux.get("files") or {}
    if not win_files:
        raise ValueError(f"No Python files found under {windows_root / 'chimera_tp'}")
    if win_files != linux_files:
        changed = sorted(p for p in win_files.keys() | linux_files.keys() if win_files.get(p) != linux_files.get(p))
        raise ValueError(f"Node source parity mismatch ({len(changed)} files): {', '.join(changed[:5])}")

    dll_path = windows_root / "chimera_tp" / "_chimera_core.dll"
    if not dll_path.is_file():
        raise FileNotFoundError(f"Windows native library missing: {dll_path}")
    win_native_sha256 = hashlib.sha256(dll_path.read_bytes()).hexdigest()
    linux_native_sha256 = str(linux.get("mapped_native_sha256") or "").strip()
    if not linux_native_sha256:
        raise ValueError("svhome mapped native library (_chimera_core.so) not attested in /proc/<pid>/maps")

    receipt: dict[str, Any] = {
        "schema": "chimera.workstation-rollout/1",
        "release": clean_epoch,
        "mode": mode,
        "verified_utc": datetime.now(timezone.utc).isoformat(),
        "source_sha256": win_files,
        "native_sha256": {
            "win-desktop": win_native_sha256,
            "svhome": linux_native_sha256,
        },
        "verified_python_files": len(win_files),
        "rollback_epoch": str(rollback_epoch or ""),
        "nodes": {
            "win-desktop": {
                "root": str(windows_root),
                "pid": int(win_live["pid"]),
                "version": str(win_live["version"]),
                "started_at": str(win_live["started_at"]),
            },
            "svhome": {
                "root": linux_root,
                "pid": int(linux_live["pid"]),
                "version": str(linux_live["version"]),
                "started_at": str(linux_live["started_at"]),
            },
        },
        "live": live,
        "peer_transport": route,
    }
    git_meta = _read_git_metadata(Path(__file__).resolve().parents[1])
    if git_meta:
        receipt["git"] = git_meta
    if extra_metadata:
        for key, val in extra_metadata.items():
            if key not in receipt:
                receipt[key] = val

    if out_path is not None:
        target = Path(out_path)
        _atomic_write_text(target, json.dumps(receipt, indent=2, ensure_ascii=False) + "\n")
    return receipt


def _build_windows_soak_schtask_script(
    python_exe: Path | str,
    monitor_script: Path | str,
    *,
    out_path: Path | str,
    rollout_path: Path | str,
    release: str,
    windows_pid: int,
    linux_pid: int,
    interval: int = _DEFAULT_SOAK_INTERVAL,
    task_name: str = _DEFAULT_SOAK_TASK_NAME,
    work_dir: Path | str | None = None,
    reattach: bool = False,
) -> str:
    if not str(task_name or "").strip():
        raise ValueError("task_name must be non-empty")
    if not str(release or "").strip():
        raise ValueError("release must be non-empty")
    win_pid = int(windows_pid)
    lin_pid = int(linux_pid)
    if win_pid <= 0 or lin_pid <= 0:
        raise ValueError(f"PIDs must be positive integers: windows_pid={win_pid}, linux_pid={lin_pid}")
    interval_int = int(interval)
    if not (15 <= interval_int <= 300):
        raise ValueError(f"interval must be within 15..300 seconds, got {interval!r}")

    argv = [
        "-I",
        "-B",
        str(monitor_script),
        "--out",
        str(out_path),
        "--release",
        str(release),
        "--rollout",
        str(rollout_path),
        "--windows-pid",
        str(win_pid),
        "--linux-pid",
        str(lin_pid),
        "--interval",
        str(interval_int),
    ]
    if reattach:
        argv.append("--reattach")

    arg_str = subprocess.list2cmdline(argv)
    resolved_work_dir = str(work_dir) if work_dir is not None else str(Path(monitor_script).resolve().parents[1])

    task_lit = _ps_single_quote(str(task_name))
    exe_lit = _ps_single_quote(str(python_exe))
    arg_lit = _ps_single_quote(arg_str)
    dir_lit = _ps_single_quote(resolved_work_dir)

    return (
        "$ErrorActionPreference = 'Stop'; "
        f"$taskName = {task_lit}; "
        f"$exe = {exe_lit}; "
        f"$argStr = {arg_lit}; "
        f"$workDir = {dir_lit}; "
        "$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue; "
        "if ($null -ne $existing) { "
        "try { Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue } catch {}; "
        "Start-Sleep -Milliseconds 300 "
        "}; "
        "$action = New-ScheduledTaskAction -Execute $exe -Argument $argStr -WorkingDirectory $workDir; "
        "$userId = if ($env:USERDOMAIN) { \"$($env:USERDOMAIN)\\$($env:USERNAME)\" } else { $env:USERNAME }; "
        "$principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited; "
        "$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Seconds 0); "
        "$settings.ExecutionTimeLimit = 'PT0S'; "
        "$settings.RestartCount = 0; "
        "Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Settings $settings -Force | Out-Null; "
        "Start-ScheduledTask -TaskName $taskName"
    )


def launch_soak_monitor(
    epoch: str,
    *,
    tasks_dir: Path | str | None = None,
    peer: str = _DEFAULT_SOAK_PEER,
    interval: int = _DEFAULT_SOAK_INTERVAL,
    task_name: str = _DEFAULT_SOAK_TASK_NAME,
    rollback_epoch: str = "",
    dry_run: bool = False,
    force_new: bool = False,
    reattach: bool = False,
    python_exe: Path | str | None = None,
    parity_mod: Any | None = None,
    budget_mod: Any | None = None,
) -> dict[str, Any]:
    """Generate rollout receipt and launch an out-of-daemon 24h soak task on Windows."""
    if not _is_windows():
        return {
            "ok": True,
            "supported": False,
            "action": "skipped_non_windows",
            "epoch": epoch,
        }

    clean_epoch = str(epoch or "").strip()
    if not clean_epoch:
        raise ValueError("epoch must be non-empty")

    repo_root = Path(__file__).resolve().parents[1]
    out_dir = Path(tasks_dir).resolve() if tasks_dir is not None else (repo_root / "tasks").resolve()
    monitor_script = (Path(__file__).resolve().parent / "monitor_daemon_budget.py").resolve()
    if not monitor_script.is_file():
        raise FileNotFoundError(f"Soak monitor script missing: {monitor_script}")

    budget = budget_mod if budget_mod is not None else _load_sibling_script("monitor_daemon_budget")
    live, route = budget.readings()
    win_pid = int(live["win-desktop"]["pid"])
    linux_pid = int(live["svhome"]["pid"])

    base_out = out_dir / f"live_daemon_soak_{clean_epoch}.json"
    base_rollout = out_dir / f"workstation_rollout_{clean_epoch}.json"

    if not force_new:
        candidates = [base_out] + sorted(
            (p for p in out_dir.glob(f"live_daemon_soak_{clean_epoch}_*.json") if p != base_out),
            reverse=True,
        )
        for existing_out in candidates:
            if _soak_report_is_fresh_for_pids(
                existing_out,
                epoch=clean_epoch,
                windows_pid=win_pid,
                linux_pid=linux_pid,
                interval=interval,
            ):
                summary = _read_soak_summary(existing_out)
                existing_rollout = (
                    out_dir / str(summary["rollout_receipt"])
                    if summary and summary.get("rollout_receipt")
                    else base_rollout
                )
                return {
                    "ok": True,
                    "supported": True,
                    "action": "soak_already_running",
                    "epoch": clean_epoch,
                    "task_name": task_name,
                    "out_path": str(existing_out),
                    "rollout_path": str(existing_rollout),
                    "windows_pid": win_pid,
                    "linux_pid": linux_pid,
                    "interval_seconds": int(interval),
                    "summary": summary,
                }

    receipt = build_workstation_rollout_receipt(
        clean_epoch,
        out_path=None,
        peer=peer,
        rollback_epoch=rollback_epoch,
        parity_mod=parity_mod,
        budget_mod=budget,
        precomputed_readings=(live, route),
    )

    if base_out.exists() or base_out.with_suffix(".jsonl").exists():
        suffix = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_path = out_dir / f"live_daemon_soak_{clean_epoch}_{suffix}.json"
        rollout_path = out_dir / f"workstation_rollout_{clean_epoch}_{suffix}.json"
    else:
        out_path = base_out
        rollout_path = base_rollout

    chosen_python = _select_soak_python(python_exe)
    ps = _build_windows_soak_schtask_script(
        chosen_python,
        monitor_script,
        out_path=out_path,
        rollout_path=rollout_path,
        release=clean_epoch,
        windows_pid=win_pid,
        linux_pid=linux_pid,
        interval=interval,
        task_name=task_name,
        work_dir=repo_root,
        reattach=reattach,
    )

    if dry_run:
        return {
            "ok": True,
            "supported": True,
            "action": "dry_run_would_launch_soak",
            "epoch": clean_epoch,
            "task_name": task_name,
            "python_exe": str(chosen_python),
            "monitor_script": str(monitor_script),
            "out_path": str(out_path),
            "rollout_path": str(rollout_path),
            "windows_pid": win_pid,
            "linux_pid": linux_pid,
            "interval_seconds": int(interval),
            "verified_python_files": receipt["verified_python_files"],
            "peer_transport": receipt["peer_transport"],
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(rollout_path, json.dumps(receipt, indent=2, ensure_ascii=False) + "\n")

    creation_flags = 0x08000000 if os.name == "nt" else 0
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
        check=True,
        creationflags=creation_flags,
    )
    return {
        "ok": True,
        "supported": True,
        "action": "soak_started",
        "epoch": clean_epoch,
        "task_name": task_name,
        "python_exe": str(chosen_python),
        "monitor_script": str(monitor_script),
        "out_path": str(out_path),
        "journal_path": str(out_path.with_suffix(".jsonl")),
        "rollout_path": str(rollout_path),
        "windows_pid": win_pid,
        "linux_pid": linux_pid,
        "interval_seconds": int(interval),
        "execution_time_limit": "PT0S",
        "verified_python_files": receipt["verified_python_files"],
        "peer_transport": receipt["peer_transport"],
    }


def audit_soak_task(task_name: str = _DEFAULT_SOAK_TASK_NAME, timeout_s: float = 8.0) -> dict[str, Any]:
    """Read-only audit of the out-of-daemon 24h soak Windows ScheduledTask and its latest report."""
    if os.name != "nt":
        return {"ok": True, "supported": False, "present": False, "task_name": task_name}
    task_lit = _ps_single_quote(task_name)
    ps = (
        f"$t = Get-ScheduledTask -TaskName {task_lit} -ErrorAction SilentlyContinue; "
        "if ($null -eq $t) { "
        "[pscustomobject]@{ present = $false } | ConvertTo-Json -Compress "
        "} else { "
        "$a = $t.Actions[0]; "
        "[pscustomobject]@{"
        "present = $true; "
        "task_name = [string]$t.TaskName; "
        "state = [string]$t.State; "
        "logon_type = [string]$t.Principal.LogonType; "
        "user_id = [string]$t.Principal.UserId; "
        "execution_time_limit = [string]$t.Settings.ExecutionTimeLimit; "
        "working_directory = [string]$a.WorkingDirectory; "
        "execute = [string]$a.Execute; "
        "arguments = [string]$a.Arguments"
        "} | ConvertTo-Json -Compress }"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=max(2.0, float(timeout_s)),
            creationflags=0x08000000,
        )
        if proc.returncode != 0:
            return {
                "ok": False,
                "supported": True,
                "present": None,
                "task_name": task_name,
                "error": (proc.stderr or proc.stdout or "query_failed").strip()[-400:],
            }
        data = json.loads((proc.stdout or "{}").strip())
    except Exception as exc:
        return {"ok": False, "supported": True, "present": None, "task_name": task_name, "error": str(exc)}

    if not data.get("present"):
        return {"ok": True, "supported": True, "present": False, "task_name": task_name}

    logon_type = str(data.get("logon_type") or "")
    exec_limit = str(data.get("execution_time_limit") or "")
    interactive = logon_type.lower() == "interactive"
    unlimited = exec_limit in ("PT0S", "")
    warnings: list[str] = []
    if not interactive:
        warnings.append(f"logon_type_not_interactive:{logon_type}")
    if not unlimited:
        warnings.append(f"execution_time_limit_capped:{exec_limit}")

    arguments = str(data.get("arguments") or "")
    out_path = _extract_soak_out_path(arguments)
    summary = _read_soak_summary(out_path) if out_path is not None else None
    return {
        "ok": True,
        "supported": True,
        "present": True,
        "task_name": data.get("task_name") or task_name,
        "state": data.get("state"),
        "logon_type": logon_type,
        "user_id": data.get("user_id"),
        "execution_time_limit": exec_limit,
        "working_directory": data.get("working_directory"),
        "execute": data.get("execute"),
        "arguments": arguments,
        "interactive_logon": interactive,
        "unlimited_execution_time": unlimited,
        "warnings": warnings,
        "clean": interactive and unlimited,
        "report": summary,
    }


def _strict_object(text: str) -> dict[str, Any]:
    def finite(token):
        result = float(token)
        if not math.isfinite(result):
            raise ValueError("non-finite number")
        return result

    def unique(pairs):
        record = dict(pairs)
        if len(record) != len(pairs):
            raise ValueError("duplicate release field")
        return record

    value = json.loads(text, object_pairs_hook=unique, parse_float=finite, parse_constant=finite)
    if not isinstance(value, dict):
        raise ValueError("expected object")
    return value


def _release_record(path: Path) -> dict[str, Any]:
    """Read a single unambiguous manifest. Never treat damage as an unmanaged node."""
    value = _strict_object(path.read_text(encoding="utf-8"))
    epoch = value.get("epoch")
    if (not isinstance(epoch, str) or not epoch.strip() or epoch in (".", "..")
            or epoch != epoch.strip() or re.search(r"[\\/:\x00]", epoch)):
        raise ValueError("invalid release name")
    rollback = value.get("rollback_epoch", "")
    if (not isinstance(rollback, str) or rollback != rollback.strip() or rollback in (".", "..")
            or re.search(r"[\\/:\x00]", rollback)):
        raise ValueError("invalid rollback name")
    for key in ("tree_sha256", "manifest_sha256"):
        if key in value and (not isinstance(value[key], str) or not re.fullmatch(r"[0-9a-f]{64}", value[key])):
            raise ValueError("invalid release digest")
    return value


def _same_release(root: Path, epoch: str, directory: object) -> bool:
    if not isinstance(directory, str) or not directory:
        return False
    try:
        return Path(directory).resolve() == root.resolve() / epoch
    except (ValueError, RuntimeError, OSError):
        return False


def _checked_stage(root, desired, expected=None):
    """Rehash managed releases even when the daemon's path and PID look right."""
    proof = _load_sibling_script("chimera_restart_proof")
    path = root / "DESIRED_RELEASE.json"
    raw = path.read_bytes()
    if _release_record(path) != desired:
        raise ValueError("desired release changed")
    digest = proof.verify_stage(root / desired["epoch"], _release_record, desired=desired, expected=expected)
    if path.read_bytes() != raw:
        raise ValueError("desired release changed during inspection")
    return digest


def _receipt_status(root: Path, desired: dict[str, Any], live: dict[str, Any], *,
                    anchor_url: str = "http://127.0.0.1:9780", task_name: str = "ChimeraHyperDashboard",
                    timeout_s: float = 2.5) -> dict[str, Any]:
    """A successful health probe is independent of the last actual deployment."""
    try:
        prior = _release_record(root / "RELEASE_RECEIPT.json")
    except FileNotFoundError:
        return {"state": "missing"}
    except (OSError, ValueError, RecursionError):
        return {"state": "invalid"}
    previous = prior.get("live")
    if not isinstance(previous, dict):
        return {"state": "invalid"}
    pid = previous.get("pid")
    tree_bound = "tree_sha256" in prior and prior["tree_sha256"] == desired.get("tree_sha256")
    compatible = (
        prior.get("ok") is True and prior.get("rolled_back") is False
        and prior["epoch"] == desired["epoch"]
        and prior.get("rollback_epoch", "") == desired.get("rollback_epoch", "")
        and ("tree_sha256" not in prior or tree_bound)
        and type(pid) is int and type(live.get("pid")) is int and pid > 0 and live["pid"] > 0
        and _same_release(root, desired["epoch"], previous.get("runtime_source_dir"))
        and _same_release(root, desired["epoch"], live.get("runtime_source_dir"))
    )
    result = {"state": "stale", "epoch": prior["epoch"], "pid": pid, "tree_bound": tree_bound}
    if not compatible:
        return result
    managed = desired.get("schema") == "chimera.desired_release.v1"
    if managed:
        try:
            _checked_stage(root, desired, prior.get("manifest_sha256"))
        except (OSError, KeyError, TypeError, ValueError, RuntimeError, ImportError) as exc:
            result["identity_error"] = str(exc) if type(exc) is ValueError else type(exc).__name__
            return result
    if _is_windows() and managed and "converged_at" in prior and tree_bound:
        try:
            proof = _load_sibling_script("chimera_restart_proof")
            result.update(proof.classify(
                root, desired, prior, live, anchor_url=anchor_url, task_name=task_name, timeout_s=timeout_s,
                read_record=_release_record, probe=_probe_health_once, task_query=audit_windows_schtask,
                strict_object=_strict_object,
            ))
        except Exception as exc:
            # Missing process access, a disappearing PID or incomplete evidence must never
            # authorize a rebind. Keep the actual rollout's PID and timestamp intact.
            result["identity_error"] = str(exc) if type(exc) is ValueError else type(exc).__name__
    elif pid == live["pid"]:
        result["state"] = "current"
    return result


def audit_preflight(
    releases_root: Path,
    *,
    anchor_url: str = "http://127.0.0.1:9780",
    task_name: str = "ChimeraHyperDashboard",
    soak_task_name: str = _DEFAULT_SOAK_TASK_NAME,
    dropin_dir: Path | None = None,
    managed_name: str = _MANAGED_DROPIN_NAME,
    timeout_s: float = 2.5,
) -> dict[str, Any]:
    """Strictly read-only pre-flight audit of OS supervisor config, live daemon health & session parity."""
    desired_path = releases_root / "DESIRED_RELEASE.json"
    findings: list[str] = []
    try:
        desired = _release_record(desired_path)
    except FileNotFoundError:
        desired = {}
    except (OSError, ValueError, RecursionError):
        desired = {}
        findings.append("desired:invalid")
    desired_epoch = desired.get("epoch")

    live: dict[str, Any]
    try:
        healthy, info = _probe_health_once(anchor_url, "", request_timeout_s=timeout_s)
        live = {"reachable": True, "healthy": healthy, **info}
    except Exception as exc:
        live = {"reachable": False, "healthy": False, "error": str(exc)}

    if not live.get("reachable"):
        findings.append("live:unreachable")
    elif not live.get("healthy"):
        for fail in live.get("gate_failures") or ["unhealthy"]:
            findings.append(f"live:{fail}")

    receipt = {"state": "unknown" if "desired:invalid" in findings else "unmanaged"}
    if desired_epoch:
        if live["reachable"] and not _same_release(releases_root, desired_epoch, live.get("runtime_source_dir")):
            findings.append("live:release_mismatch")
        receipt = _receipt_status(releases_root, desired, live, anchor_url=anchor_url,
                                  task_name=task_name, timeout_s=timeout_s)
        if receipt["state"] not in ("current", "verified_restart"):
            findings.append("receipt:" + receipt["state"])

    result: dict[str, Any] = {
        "ok": True,
        "mode": "audit_only",
        "os": os.name,
        "releases_root": str(releases_root),
        "desired_epoch": desired_epoch,
        "receipt": receipt,
        "anchor_url": anchor_url,
        "live": live,
    }

    if os.name == "nt":
        schtask = audit_windows_schtask(task_name=task_name)
        soak = audit_soak_task(task_name=soak_task_name)
        parity = _windows_session_parity(live.get("pid") if live.get("reachable") else None)
        result["windows_schtask"] = schtask
        result["soak_monitor"] = soak
        result["session_parity"] = parity
        if not schtask.get("ok"):
            findings.append(f"schtask_audit_error:{schtask.get('error')}")
        else:
            findings.extend(f"schtask:{w}" for w in schtask.get("warnings") or [])
        if soak.get("ok") and soak.get("present") is True:
            findings.extend(f"soak_task:{w}" for w in soak.get("warnings") or [])
        if parity.get("same_session") is False:
            findings.append(
                f"session_mismatch:caller={parity.get('caller_session_id')},daemon={parity.get('daemon_session_id')}"
            )
    else:
        dropins = audit_linux_systemd_dropins(
            dropin_dir if dropin_dir is not None else _default_linux_dropin_dir(),
            managed_name=managed_name,
        )
        result["linux_systemd_dropins"] = dropins
        for c in dropins.get("conflicting_working_dir_dropins") or []:
            findings.append(f"systemd_conflicting_working_dir_dropin:{c}")
        if not dropins.get("compact_index_cache_configured"):
            findings.append("systemd_missing_compact_index_cache")

    result["findings"] = findings
    result["clean"] = len(findings) == 0
    return result


def _publish_current(releases_root: Path, target: Path, live: dict[str, Any]) -> dict[str, Any]:
    """Repair the Linux runtime alias only after confirming the actual live directory."""
    link = releases_root / "current"
    root = releases_root.resolve()
    destination = target.resolve()
    if (destination.parent != root or target.is_symlink() or target.name == "current"
            or not (destination / "chimera_tp").is_dir()
            or Path(live.get("runtime_source_dir") or "").resolve() != destination):
        return {"ok": False, "error": "live_directory_mismatch"}
    if link.is_symlink():
        previous = link.resolve()
        if previous == destination:
            return {"ok": True, "action": "unchanged", "epoch": target.name}
        if previous.parent != root:
            return {"ok": False, "error": "unmanaged_current_link"}
    elif link.exists():
        return {"ok": False, "error": "current_is_not_symlink"}
    tmp = link.with_name(f".current.{os.getpid()}.{time.time_ns()}")
    tmp.symlink_to(destination, target_is_directory=True)
    try:
        os.replace(tmp, link)
    finally:
        if tmp.is_symlink():
            tmp.unlink()
    return {"ok": True, "action": "updated", "epoch": target.name}


def _record_current(result, releases_root, target, live):
    if _is_windows() or os.name != "posix":
        return
    try:
        alias = _publish_current(releases_root, target, live)
    except (OSError, RuntimeError) as exc:
        alias = {"ok": False, "error": str(exc)}
    result["current_link"] = alias
    if not alias["ok"]:
        result.update(ok=False, error="current_link_not_converged")


def converge(
    releases_root: Path,
    anchor_url: str = "http://127.0.0.1:9780",
    dry_run: bool = False,
    *,
    task_name: str = "ChimeraHyperDashboard",
    dropin_dir: Path | None = None,
    auto_soak: bool = False,
    soak_dir: Path | None = None,
    soak_task_name: str = _DEFAULT_SOAK_TASK_NAME,
    soak_interval: int = _DEFAULT_SOAK_INTERVAL,
    soak_peer: str = _DEFAULT_SOAK_PEER,
    force_new_soak: bool = False,
    reattach_soak: bool = False,
) -> dict[str, Any]:
    desired_path = releases_root / "DESIRED_RELEASE.json"
    receipt_path = releases_root / "RELEASE_RECEIPT.json"
    if not desired_path.is_file():
        return {"ok": True, "action": "noop", "reason": "no_desired_manifest"}

    try:
        desired = _release_record(desired_path)
    except (OSError, ValueError, RecursionError) as exc:
        return {"ok": False, "error": f"invalid_desired_manifest:{exc}"}
    epoch = desired["epoch"]
    rollback_epoch = str(desired.get("rollback_epoch") or "").strip()
    target_dir = releases_root / epoch
    if not epoch or not (target_dir / "chimera_tp").is_dir():
        return {"ok": False, "error": f"staged_release_missing:{epoch}"}

    managed = desired.get("schema") == "chimera.desired_release.v1"
    manifest_digest = None
    if managed:
        try:
            manifest_digest = _checked_stage(releases_root, desired)
        except (OSError, KeyError, TypeError, ValueError, RuntimeError, ImportError) as exc:
            return {"ok": False, "error": "release_integrity", "epoch": epoch, "detail": str(exc)}

    def _maybe_launch_soak() -> dict[str, Any] | None:
        if not auto_soak:
            return None
        try:
            return launch_soak_monitor(
                epoch,
                tasks_dir=soak_dir,
                peer=soak_peer,
                interval=soak_interval,
                task_name=soak_task_name,
                rollback_epoch=rollback_epoch,
                dry_run=dry_run,
                force_new=force_new_soak,
                reattach=reattach_soak,
            )
        except Exception as exc:
            return {"ok": False, "action": "soak_launch_error", "epoch": epoch, "error": str(exc)}

    # Idempotency check: if live daemon already serves this exact epoch + exact 6 MCP tools + RSS < 80 MiB, skip!
    already_ok, live_info = _probe_health(anchor_url, epoch, timeout_s=1.5)
    if already_ok:
        # The health probe can race a write even if there is no prior receipt.
        if managed:
            try:
                _checked_stage(releases_root, desired, manifest_digest)
            except (OSError, KeyError, TypeError, ValueError, RuntimeError, ImportError) as exc:
                return {"ok": False, "error": "release_integrity", "epoch": epoch, "detail": str(exc)}
        res: dict[str, Any] = {"ok": True, "action": "already_converged", "epoch": epoch, "live": live_info}
        res["receipt"] = _receipt_status(releases_root, desired, live_info, anchor_url=anchor_url,
                                         task_name=task_name)
        if managed and res["receipt"].get("identity_error"):
            res.update(ok=False, error="release_identity")
            return res
        if not dry_run:
            _record_current(res, releases_root, target_dir, live_info)
        soak_info = _maybe_launch_soak() if res["ok"] else None
        if soak_info is not None:
            res["soak"] = soak_info
        return res

    if dry_run:
        return {"ok": True, "action": "dry_run_would_converge", "epoch": epoch, "target_dir": str(target_dir)}

    anchor_port = urllib.parse.urlparse(anchor_url).port or 9780

    def _run_apply(rel: Path) -> dict[str, Any]:
        if _is_windows():
            if task_name == "ChimeraHyperDashboard" and anchor_port == 9780:
                res = _apply_windows_schtask(rel)
            else:
                res = _apply_windows_schtask(rel, task_name=task_name, port=anchor_port)
        else:
            if dropin_dir is None:
                res = _apply_linux_systemd(rel)
            else:
                res = _apply_linux_systemd(rel, dropin_dir=dropin_dir)
        return res if isinstance(res, dict) else {"ok": True}

    manifest_path = target_dir / "RELEASE_MANIFEST.json"
    if managed:
        # Health polling can take seconds. Check again at the OS boundary.
        try:
            _checked_stage(releases_root, desired, manifest_digest)
        except (OSError, KeyError, TypeError, ValueError, RuntimeError, ImportError) as exc:
            return {"ok": False, "error": "release_integrity", "epoch": epoch, "detail": str(exc)}
    elif manifest_path.is_file():
        manifest_digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    apply_info = _run_apply(target_dir)
    healthy, info = _probe_health(anchor_url, epoch, timeout_s=12.0)
    integrity_error = ""
    if managed and healthy:
        try:
            _checked_stage(releases_root, desired, manifest_digest)
        except (OSError, KeyError, TypeError, ValueError, RuntimeError, ImportError) as exc:
            healthy = False
            integrity_error = str(exc) or type(exc).__name__

    rolled_back = False
    rollback_apply_info: dict[str, Any] | None = None
    if not healthy and rollback_epoch and rollback_epoch != epoch and (releases_root / rollback_epoch / "chimera_tp").is_dir():
        fallback = releases_root / rollback_epoch
        try:
            if managed:
                proof = _load_sibling_script("chimera_restart_proof")
                rollback_digest = proof.verify_stage(fallback, _release_record)
            rollback_apply_info = _run_apply(fallback)
            rolled_back, info = _probe_health(anchor_url, rollback_epoch, timeout_s=10.0)
            if managed and rolled_back:
                proof.verify_stage(fallback, _release_record, expected=rollback_digest)
        except (OSError, KeyError, TypeError, ValueError, RuntimeError, ImportError) as exc:
            rolled_back = False
            rollback_apply_info = {"ok": False, "error": "rollback_failed", "detail": str(exc)}

    receipt: dict[str, Any] = {
        "ok": healthy,
        "epoch": epoch,
        "rollback_epoch": rollback_epoch,
        "rolled_back": rolled_back,
        "converged_at": round(time.time(), 3),
        "apply": apply_info,
        "superseded_dropins": apply_info.get("superseded_dropins", []),
        "rollback_apply": rollback_apply_info,
        "live": info,
    }
    if "tree_sha256" in desired:
        receipt["tree_sha256"] = desired["tree_sha256"]
    if manifest_digest:
        receipt["manifest_sha256"] = manifest_digest
    if integrity_error:
        receipt.update(error="release_integrity", detail=integrity_error)
    if healthy or rolled_back:
        live_target = releases_root / rollback_epoch if rolled_back else target_dir
        _record_current(receipt, releases_root, live_target, info)
    if receipt["ok"] and not rolled_back:
        soak_info = _maybe_launch_soak()
        if soak_info is not None:
            receipt["soak"] = soak_info
    _atomic_write_text(receipt_path, json.dumps(receipt, indent=2, ensure_ascii=False))
    return receipt


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="CHIMERA OS-Supervisor Release Convergence Watcher")
    ap.add_argument("--releases-root", default=str(_default_releases_root()))
    ap.add_argument("--anchor-url", default="http://127.0.0.1:9780")
    ap.add_argument("--task-name", default="ChimeraHyperDashboard")
    ap.add_argument("--dropin-dir", default=None)
    ap.add_argument("--converge", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--audit-only", action="store_true")
    ap.add_argument(
        "--auto-soak",
        action="store_true",
        default=_env_truthy("CHIMERA_WATCHER_AUTO_SOAK"),
        help="Automatically build rollout receipt and start the 24h soak monitor task after healthy convergence",
    )
    ap.add_argument(
        "--soak-only",
        action="store_true",
        help="Build rollout receipt and launch the 24h soak monitor for the active release without restarting daemons",
    )
    ap.add_argument("--release", default=None, help="Explicit release epoch override for --soak-only")
    ap.add_argument(
        "--soak-dir",
        default=str(Path(__file__).resolve().parents[1] / "tasks"),
        help="Directory for rollout receipt and 24h soak JSON/JSONL artifacts",
    )
    ap.add_argument("--soak-task-name", default=_DEFAULT_SOAK_TASK_NAME)
    ap.add_argument("--soak-interval", type=int, default=_DEFAULT_SOAK_INTERVAL)
    ap.add_argument("--peer", default=_DEFAULT_SOAK_PEER)
    ap.add_argument("--force-new-soak", action="store_true")
    ap.add_argument("--reattach-soak", action="store_true")
    args = ap.parse_args(argv)

    releases_root = Path(args.releases_root)
    dropin_path = Path(args.dropin_dir) if args.dropin_dir else None
    soak_dir = Path(args.soak_dir) if args.soak_dir else None

    if args.audit_only:
        res = audit_preflight(
            releases_root,
            anchor_url=args.anchor_url,
            task_name=args.task_name,
            soak_task_name=args.soak_task_name,
            dropin_dir=dropin_path,
        )
    elif args.soak_only:
        epoch = str(args.release or "").strip()
        rollback_epoch = ""
        desired_path = releases_root / "DESIRED_RELEASE.json"
        if desired_path.is_file():
            try:
                desired = json.loads(desired_path.read_text(encoding="utf-8"))
                if not epoch:
                    epoch = str(desired.get("epoch") or "").strip()
                rollback_epoch = str(desired.get("rollback_epoch") or "").strip()
            except Exception:
                pass
        if not epoch:
            res = {"ok": False, "error": "missing_release_epoch"}
        else:
            healthy, live_info = _probe_health(args.anchor_url, epoch, timeout_s=3.0)
            if not healthy:
                res = {"ok": False, "action": "soak_blocked_unhealthy", "epoch": epoch, "live": live_info}
            else:
                try:
                    soak_res = launch_soak_monitor(
                        epoch,
                        tasks_dir=soak_dir,
                        peer=args.peer,
                        interval=args.soak_interval,
                        task_name=args.soak_task_name,
                        rollback_epoch=rollback_epoch,
                        dry_run=args.dry_run,
                        force_new=args.force_new_soak,
                        reattach=args.reattach_soak,
                    )
                    res = {"ok": bool(soak_res.get("ok")), "mode": "soak_only", "epoch": epoch, "live": live_info, "soak": soak_res}
                except Exception as exc:
                    res = {"ok": False, "mode": "soak_only", "epoch": epoch, "live": live_info, "error": str(exc)}
    else:
        res = converge(
            releases_root,
            anchor_url=args.anchor_url,
            dry_run=args.dry_run,
            task_name=args.task_name,
            dropin_dir=dropin_path,
            auto_soak=bool(args.auto_soak),
            soak_dir=soak_dir,
            soak_task_name=args.soak_task_name,
            soak_interval=args.soak_interval,
            soak_peer=args.peer,
            force_new_soak=bool(args.force_new_soak),
            reattach_soak=bool(args.reattach_soak),
        )
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
