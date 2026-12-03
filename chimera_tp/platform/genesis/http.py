"""Authority split for the anchor HTTP adapter and the standalone kernel."""

from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlsplit

from . import Rejected

WIRE_BYTES = 4 * 1024**2


def loopback(host):
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _trusted_operator_host(host):
    if not host:
        return False
    norm = host.strip().lower().rstrip(".")
    raw = os.environ.get("CHIMERA_OPERATOR_HOSTS", "")
    if not raw:
        return False
    allowed = {h.strip().lower().rstrip(".") for h in raw.split(",") if h.strip()}
    return norm in allowed


def admit(method, path, headers, client, mode):
    target = urlsplit("//" + headers.get("Host", ""))
    origin = headers.get("Origin")
    if origin and (urlsplit(origin).netloc != target.netloc or urlsplit(origin).scheme not in ("http", "https")):
        raise Rejected("cross_origin_denied", 403)
    if (target.hostname or "").endswith(".chimera.local"):
        raise Rejected("virtual_host_denied", 403)
    if method == "POST":
        size = headers.get("Content-Length", "")
        if not size.isascii() or not size.isdigit() or len(size) > 8 or int(size) > WIRE_BYTES:
            raise Rejected("invalid_genesis_body_length", 413)
        if (headers.get("Transfer-Encoding") or
                headers.get("Content-Type", "").partition(";")[0].strip().lower() != "application/json"):
            raise Rejected("expected_json", 415)
    if path == "/v1/genesis/peer":
        if method != "POST" or mode != "federated" or origin:
            raise Rejected("peer_transport_denied", 403)
        return
    if method == "GET" and path == "/v1/genesis/spore" and mode == "federated" and not origin:
        return
    if not loopback(client) or not (loopback(target.hostname) or _trusted_operator_host(target.hostname)):
        raise Rejected("local_operator_required", 403)
