"""Local Tailscale presence for background probes. Unknown peers keep ordinary routing."""

from __future__ import annotations

import ipaddress
import json
import os
import subprocess
import threading
import time
from urllib.parse import urlsplit


_lock = threading.Lock()
_expires = 0.0
_online: dict[str, bool] = {}
_v4 = ipaddress.ip_network("100.64.0.0/10")
_v6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")


def _tailnet_host(host: str) -> bool:
    if host.endswith(".ts.net") or "." not in host and ":" not in host:
        return bool(host) and host != "localhost"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip in (_v4 if ip.version == 4 else _v6)


def _local_status() -> dict[str, bool]:
    # The CLI queries tailscaled locally, including its protected pipe on Windows.
    result = subprocess.run(
        ["tailscale", "status", "--json"], capture_output=True, timeout=2,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if result.returncode:
        return {}
    status = json.loads(result.stdout)
    if status.get("BackendState") != "Running":
        return {}
    records = {}
    for peer in (status.get("Peer") or {}).values():
        online = peer.get("Online")
        if type(online) is not bool:
            continue
        for alias in [peer.get("DNSName"), peer.get("HostName"), *(peer.get("TailscaleIPs") or [])]:
            if alias:
                name = str(alias).lower().rstrip(".")
                records[name] = records.get(name, False) or online
    return records


def known_offline(origin: str) -> bool:
    global _expires, _online
    host = (urlsplit(origin).hostname or "").lower().rstrip(".")
    if not _tailnet_host(host):
        return False
    with _lock:
        if time.monotonic() >= _expires:
            try:
                _online = _local_status()
            except (OSError, ValueError, TypeError, AttributeError, subprocess.TimeoutExpired):
                _online = {}
            _expires = time.monotonic() + 15
        return _online.get(host) is False
