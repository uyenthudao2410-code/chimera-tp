"""Read-only release inventory and Windows launch checks after a reboot.

The caller supplies its strict JSON reader and loopback health probe. Do not import
code from the directory being examined or update deployment receipts here.
"""
from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
import re
import stat
import time
from typing import Any
import urllib.parse
import urllib.request


_ENDPOINTS = ["/.well-known/chimera.json", "/mcp", "/remote", "/remote/rtc/status"]


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _time(value):
    _require(type(value) in (int, float) and 0 < value < 2**48 and math.isfinite(value), "timestamp")
    return value


def _clock(pid):
    import psutil
    return psutil.boot_time(), psutil.Process(pid).create_time()


def _process(pid, port):
    import psutil

    proc = psutil.Process(pid)
    listeners = [c.pid for c in psutil.net_connections(kind="tcp")
                 if c.status == psutil.CONN_LISTEN and c.laddr.port == port
                 and c.laddr.ip in ("127.0.0.1", "0.0.0.0", "::", "::1")]
    result = dict(boot=psutil.boot_time(), birth=proc.create_time(), cwd=proc.cwd(),
                  exe=proc.exe(), argv=proc.cmdline()[1:], listeners=list(set(listeners)))
    _require(proc.is_running(), "process exited")
    return result


def _regular(path, directory=False):
    info = path.lstat()
    mode_ok = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    _require(mode_ok and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
             "non-regular release path")


def _sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _inventory(target, manifest, *, require_binaries=True):
    """Match the conductor's sorted top-down Python walk and verify every shipped sidecar."""
    _regular(target, directory=True)
    _regular(target / "chimera_tp", directory=True)
    _regular(target / "RELEASE_MANIFEST.json")
    native = manifest.get("binary_sha256")
    _require(isinstance(native, dict) and (native or not require_binaries), "missing binary receipts")
    observed = {}
    tree, count = hashlib.sha256(), 0

    def failed(exc):
        raise exc

    for here, dirs, names in os.walk(target, onerror=failed):
        folder = Path(here)
        for sub in dirs:
            _regular(folder / sub, directory=True)
        dirs[:] = sorted(sub for sub in dirs if sub != "__pycache__")
        for name in sorted(names):
            path = folder / name
            _regular(path)
            rel = path.relative_to(target).as_posix()
            if rel == "RELEASE_MANIFEST.json":
                continue
            if rel.startswith("chimera_tp/") and rel.endswith(".py"):
                relative = rel.removeprefix("chimera_tp/")
                tree.update(f"{relative}:{_sha(path)}\n".encode("utf-8"))
                count += 1
            else:
                _require(rel in native, "unexpected sidecar")
                observed[rel] = _sha(path)
    _require(observed == native, "binary receipts")
    _require(count == manifest["py_files"] and tree.hexdigest() == manifest["tree_sha256"], "source tree")
    return count, len(observed)


def verify_stage(target, read_record, *, desired=None, expected=None):
    """Bind the staged directory to both its source tree and sidecar manifest.

    Read the host's own inventory, never a guess based on the sender's OS.
    Both locally staged and received releases have version 1 manifests.
    """
    _regular(target, directory=True)
    path = target / "RELEASE_MANIFEST.json"
    _regular(path)
    before = _sha(path)
    manifest = read_record(path)
    _require(manifest.get("schema") == "chimera.release.manifest.v1"
             and manifest["epoch"] == target.name
             and type(manifest["py_files"]) is int and manifest["py_files"] > 0,
             "release manifest")
    if expected is not None:
        _require(before == expected, "changed manifest")
    if desired is not None:
        _require(desired["schema"] == "chimera.desired_release.v1"
                 and desired["epoch"] == target.name and type(desired["py_files"]) is int
                 and desired["py_files"] == manifest["py_files"]
                 and desired["tree_sha256"] == manifest["tree_sha256"]
                 and desired.get("manifest_sha256", before) == before, "desired release")
        dates = [manifest[k] for k in ("staged_at", "received_at") if k in manifest]
        _require(len(dates) == 1 and _time(dates[0]) <= _time(desired["requested_at"]), "release time")
    _inventory(target, manifest, require_binaries=False)
    _require(_sha(path) == before, "manifest changed during inspection")
    return before


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _check_remote(base, timeout, strict_object):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    with opener.open(base + "/remote", timeout=timeout) as response:
        _require(response.status == 200 and response.headers.get_content_type() == "text/html"
                 and len(response.read(128)) == 128, "remote UI")
    with opener.open(base + "/remote/rtc/status", timeout=timeout) as response:
        _require(response.status == 200, "RTC status")
        raw = response.read(65537)
        _require(len(raw) <= 65536, "RTC response too large")
        rtc = strict_object(raw.decode("utf-8"))
        _require(rtc.get("ok") is True and rtc.get("available") is True, "RTC unavailable")


def _healthy(live, target, pid):
    _require(type(live.get("pid")) is int and live["pid"] == pid and live.get("same_session") is True
             and type(live.get("caller_session_id")) is int
             and live["caller_session_id"] == live.get("daemon_session_id")
             and Path(live["runtime_source_dir"]).resolve() == target, "beacon identity")
    _require(live.get("beacon_ok") is True and live.get("epoch_ok") is True
             and live.get("mcp_tools_ok") is True and live.get("mcp_tools") == 6
             and live.get("rss_ok") is True and type(live.get("rss_mib")) in (int, float)
             and 0 < live["rss_mib"] < 80, "beacon health")


def _task_owner(task, task_name, proc, target, pid, boot, birth):
    _require(task.get("ok") is True and task.get("clean") is True and task.get("state") == "Running"
             and task.get("interactive_logon") is True and task.get("unlimited_execution_time") is True
             and task.get("task_name") == task_name and task.get("engine_pids") == [pid]
             and type(task.get("action_count")) is int and task["action_count"] == 1, "scheduled task")
    started = _time(task.get("last_run_ms")) / 1000
    # Scheduler timestamps are rounded to seconds. Creation time comes from the kernel.
    _require(boot <= started <= birth + 1 and birth - started < 3, "task launch time")
    _require(abs(_time(proc["boot"]) - boot) <= 1.0 and _time(proc["birth"]) == birth
             and proc["listeners"] == [pid], "listener identity")
    _require(Path(task["working_directory"]).resolve() == Path(proc["cwd"]).resolve() == target
             and Path(task["execute"]).resolve() == Path(proc["exe"]).resolve()
             and Path(proc["exe"]).name.lower() in ("python.exe", "pythonw.exe")
             and task["arguments"].split() == proc["argv"] == ["-m", "chimera_tp", "daemon"],
             "launch identity")


def classify(root: Path, desired, prior, live, *, anchor_url, task_name, timeout_s,
             read_record, probe, task_query, strict_object) -> dict[str, Any]:
    """Return current or a separate restart witness. Unproven transitions raise."""
    pid = live["pid"]
    boot, birth = map(_time, _clock(pid))
    converged = _time(prior["converged_at"])
    _require(boot < birth <= time.time() + 1, "process chronology")
    if boot <= converged:
        _require(prior["live"]["pid"] == pid and birth <= converged + 0.001, "same-boot replacement")
        return {"state": "current"}

    epoch = desired["epoch"]
    target = root.resolve() / epoch
    base = anchor_url.rstrip("/")
    address = urllib.parse.urlsplit(base)
    port = address.port
    _require(port and base == f"http://127.0.0.1:{port}", "loopback address")
    apply = prior["apply"]
    _require(apply["ok"] is True and apply["platform"] == "windows_schtask"
             and apply["task_name"] == task_name and apply["port"] == port
             and Path(apply["rel_dir"]).resolve() == target and prior.get("rollback_apply") is None,
             "previous deployment")
    _require(desired["schema"] == "chimera.desired_release.v1"
             and desired["health_endpoints"] == _ENDPOINTS
             and type(desired["py_files"]) is int and desired["py_files"] > 0
             and prior["tree_sha256"] == desired["tree_sha256"], "deployment inputs")
    _healthy(live, target, pid)
    records = (root / "DESIRED_RELEASE.json", root / "RELEASE_RECEIPT.json", target / "RELEASE_MANIFEST.json")
    first = None
    for check in range(2):
        for path in records:
            _regular(path)
        pinned = tuple(_sha(p) for p in records)
        _require(read_record(records[0]) == desired and read_record(records[1]) == prior, "changed deployment")
        manifest = read_record(records[2])
        _require(manifest.get("schema") == "chimera.release.manifest.v1"
                 and manifest["epoch"] == epoch and manifest["tree_sha256"] == desired["tree_sha256"]
                 and type(manifest["py_files"]) is int and manifest["py_files"] == desired["py_files"]
                 and _time(manifest.get("staged_at", manifest.get("received_at"))) <= _time(desired["requested_at"]) <= converged,
                 "release manifest")
        expected = prior.get("manifest_sha256")
        if "manifest_sha256" in prior:
            _require(isinstance(expected, str) and re.fullmatch("[0-9a-f]{64}", expected)
                     and expected == pinned[2], "changed manifest")
        else:
            # Old watchers did not persist a digest. Do not retroactively bind a later edit.
            _require(all(p.stat().st_mtime < boot for p in records), "post-boot legacy record")
        counts = _inventory(target, manifest)
        task = task_query(task_name=task_name)
        _task_owner(task, task_name, _process(pid, port), target, pid, boot, birth)
        _require(tuple(_sha(p) for p in records) == pinned, "record changed during inspection")
        if check:
            _require(first == pinned, "release changed while probing")
            break
        first = pinned
        _check_remote(base, timeout_s, strict_object)
        healthy, current = probe(base, epoch, request_timeout_s=timeout_s)
        _require(healthy is True, "second health probe")
        _healthy(current, target, pid)
    return {"state": "verified_restart",
            "restart": {"pid": pid, "birth": birth, "boot": boot, "port": port,
                        "py_files": counts[0], "binary_count": counts[1],
                        "manifest_sha256": pinned[2], "manifest_pinned": expected is not None,
                        "receipt_sha256": pinned[1], "desired_sha256": pinned[0]}}
