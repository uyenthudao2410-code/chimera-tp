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
import json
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
_WORKING_DIR_RE = re.compile(r"^\s*WorkingDirectory\s*=\s*(.*)$")
_ENVIRONMENT_RE = re.compile(r"^\s*Environment\s*=\s*(.*)$")
_COMPACT_INDEX_TOKEN_RE = re.compile(r'(?:^|[\s"\'])CHIMERA_COMPACT_INDEX_CACHE=([^\s"\']+)')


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
        wk = json.loads(r.read().decode("utf-8"))
    rt_dir = str(wk.get("runtime_source_dir") or "")
    mcp_req = urllib.request.Request(
        f"{base}/mcp",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(mcp_req, timeout=request_timeout_s) as mr:
        md = json.loads(mr.read().decode("utf-8"))
    tools_n = len((md.get("result") or {}).get("tools") or [])
    rss_mib = _extract_rss_mib(wk)
    pid = wk.get("pid")

    epoch_ok = (expected_epoch in rt_dir) if expected_epoch else bool(rt_dir)
    mcp_tools_ok = tools_n == int(expected_mcp_tools)
    rss_ok = True if rss_mib is None else (rss_mib < float(max_rss_mib))

    failures: list[str] = []
    if not epoch_ok:
        failures.append(f"epoch_mismatch:{expected_epoch}")
    if not mcp_tools_ok:
        failures.append(f"mcp_tools_ne_{expected_mcp_tools}:{tools_n}")
    if not rss_ok:
        failures.append(f"rss_mib_exceeds_budget:{rss_mib}>={max_rss_mib}")

    info: dict[str, Any] = {
        "pid": pid,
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
    return (epoch_ok and mcp_tools_ok and rss_ok), info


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
        f"$t = Get-ScheduledTask -TaskName {task_lit} -ErrorAction Stop; "
        "$a = $t.Actions[0]; "
        "[pscustomobject]@{"
        "task_name = [string]$t.TaskName; "
        "state = [string]$t.State; "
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
        "interactive_logon": interactive,
        "unlimited_execution_time": unlimited,
        "warnings": warnings,
        "clean": interactive and unlimited,
    }


def audit_preflight(
    releases_root: Path,
    *,
    anchor_url: str = "http://127.0.0.1:9780",
    task_name: str = "ChimeraHyperDashboard",
    dropin_dir: Path | None = None,
    managed_name: str = _MANAGED_DROPIN_NAME,
    timeout_s: float = 2.5,
) -> dict[str, Any]:
    """Strictly read-only pre-flight audit of OS supervisor config, live daemon health & session parity."""
    desired_path = releases_root / "DESIRED_RELEASE.json"
    desired_epoch: str | None = None
    if desired_path.is_file():
        try:
            desired_epoch = str(json.loads(desired_path.read_text(encoding="utf-8")).get("epoch") or "").strip() or None
        except Exception:
            desired_epoch = None

    live: dict[str, Any]
    try:
        healthy, info = _probe_health_once(anchor_url, "", request_timeout_s=timeout_s)
        live = {"reachable": True, "healthy": healthy, **info}
    except Exception as exc:
        live = {"reachable": False, "healthy": False, "error": str(exc)}

    findings: list[str] = []
    if live.get("reachable"):
        for fail in live.get("gate_failures") or []:
            findings.append(f"live:{fail}")

    result: dict[str, Any] = {
        "ok": True,
        "mode": "audit_only",
        "os": os.name,
        "releases_root": str(releases_root),
        "desired_epoch": desired_epoch,
        "anchor_url": anchor_url,
        "live": live,
    }

    if os.name == "nt":
        schtask = audit_windows_schtask(task_name=task_name)
        parity = _windows_session_parity(live.get("pid") if live.get("reachable") else None)
        result["windows_schtask"] = schtask
        result["session_parity"] = parity
        if not schtask.get("ok"):
            findings.append(f"schtask_audit_error:{schtask.get('error')}")
        else:
            findings.extend(f"schtask:{w}" for w in schtask.get("warnings") or [])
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


def converge(
    releases_root: Path,
    anchor_url: str = "http://127.0.0.1:9780",
    dry_run: bool = False,
    *,
    task_name: str = "ChimeraHyperDashboard",
    dropin_dir: Path | None = None,
) -> dict[str, Any]:
    desired_path = releases_root / "DESIRED_RELEASE.json"
    receipt_path = releases_root / "RELEASE_RECEIPT.json"
    if not desired_path.is_file():
        return {"ok": True, "action": "noop", "reason": "no_desired_manifest"}

    desired = json.loads(desired_path.read_text(encoding="utf-8"))
    epoch = str(desired.get("epoch") or "").strip()
    rollback_epoch = str(desired.get("rollback_epoch") or "").strip()
    target_dir = releases_root / epoch
    if not epoch or not (target_dir / "chimera_tp").is_dir():
        return {"ok": False, "error": f"staged_release_missing:{epoch}"}

    # Idempotency check: if live daemon already serves this exact epoch + exact 6 MCP tools + RSS < 80 MiB, skip!
    already_ok, live_info = _probe_health(anchor_url, epoch, timeout_s=1.5)
    if already_ok:
        return {"ok": True, "action": "already_converged", "epoch": epoch, "live": live_info}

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

    apply_info = _run_apply(target_dir)
    healthy, info = _probe_health(anchor_url, epoch, timeout_s=12.0)

    rolled_back = False
    rollback_apply_info: dict[str, Any] | None = None
    if not healthy and rollback_epoch and rollback_epoch != epoch and (releases_root / rollback_epoch / "chimera_tp").is_dir():
        rollback_apply_info = _run_apply(releases_root / rollback_epoch)
        rolled_back, info = _probe_health(anchor_url, rollback_epoch, timeout_s=10.0)

    receipt = {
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
    _atomic_write_text(receipt_path, json.dumps(receipt, indent=2, ensure_ascii=False))
    return receipt


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="CHIMERA OS-Supervisor Release Convergence Watcher")
    ap.add_argument("--releases-root", default=str(_default_releases_root()))
    ap.add_argument("--anchor-url", default="http://127.0.0.1:9780")
    ap.add_argument("--task-name", default="ChimeraHyperDashboard")
    ap.add_argument("--dropin-dir", default=None)
    ap.add_argument("--converge", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--audit-only", action="store_true")
    args = ap.parse_args(argv)

    dropin_path = Path(args.dropin_dir) if args.dropin_dir else None
    if args.audit_only:
        res = audit_preflight(
            Path(args.releases_root),
            anchor_url=args.anchor_url,
            task_name=args.task_name,
            dropin_dir=dropin_path,
        )
    else:
        res = converge(
            Path(args.releases_root),
            anchor_url=args.anchor_url,
            dry_run=args.dry_run,
            task_name=args.task_name,
            dropin_dir=dropin_path,
        )
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
