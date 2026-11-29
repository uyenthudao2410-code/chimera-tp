"""Translate the Egress address in a forwarded peer beacon into the caller's PHANTOM port."""

from __future__ import annotations

from contextlib import closing
import http.client
import ipaddress
import json
from urllib.parse import urlsplit
from urllib.request import ProxyHandler


def _loopback(hostname):
    if hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except (TypeError, ValueError):
        return False


def _loopback_origin(url):
    try:
        parsed = urlsplit(url or "")
        if (parsed.scheme != "http" or not _loopback(parsed.hostname) or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
            return None
        port = 80 if parsed.port is None else parsed.port
        return (parsed.hostname, port) if port > 0 else None
    except (TypeError, ValueError):
        return None


def _phantom_status(origin):
    with closing(http.client.HTTPConnection(*origin, timeout=0.8)) as connection:
        connection.request("GET", "/api/phantom/status", headers={"Connection": "close"})
        response = connection.getresponse()
        if response.status != 200:
            return {}
        raw = response.read(65537)
        return json.loads(raw) if len(raw) <= 65536 else {}


def forwarded_proxy(requested_anchor, beacon, local):
    """None keeps ordinary SDK behavior. An empty string means a peer's loopback has no verified route."""
    requested = _loopback_origin(requested_anchor)
    anchor = _loopback_origin(beacon.get("anchor_url"))
    proxy = _loopback_origin(beacon.get("egress_proxy_url"))
    if not requested or not anchor or not proxy or requested[1] == anchor[1]:
        return None
    local = local or {}
    peer = beacon.get("node_name")
    here = local.get("node_name")
    if peer and peer == here:
        return None
    controller = _loopback_origin(local.get("anchor_url"))
    if (not peer or not here or not controller or requested[1] == controller[1]
            or local.get("peer_name") not in (None, "", peer)):
        return ""
    try:
        state = _phantom_status(controller)
        client = state.get("client") or {}
        server = state.get("server") or {}
        mappings = []
        if local.get("peer_name") == peer and client.get("connected") is True and client.get("pong_stale") is False:
            mappings.append(client.get("listeners") or {})
        sessions = server.get("sessions") or []
        if (beacon.get("peer_name") == here and len(sessions) == 1
                and sessions[0].get("punched") is True):
            mappings.append(server.get("reverse_listeners") or {})
        ports = set()
        for mapping in mappings:
            ingress = mapping.get(str(anchor[1]))
            egress = mapping.get(str(proxy[1]))
            if (type(ingress) is int and ingress == requested[1] and type(egress) is int
                    and 1 <= egress <= 65535 and egress not in (ingress, controller[1])):
                ports.add(egress)
        if len(ports) == 1:
            return f"http://127.0.0.1:{ports.pop()}"
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError, http.client.HTTPException):
        pass
    return ""


class PeerProxyHandler(ProxyHandler):
    """An explicitly selected peer owns the request even when a local bypass rule matches."""

    def proxy_open(self, request, proxy, protocol):
        # The mapped proxy is an HTTP listener on this node and carries no credentials.
        request.set_proxy(urlsplit(proxy).netloc, "http")
        return None
