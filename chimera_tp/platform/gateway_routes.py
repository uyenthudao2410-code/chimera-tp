"""Bound model discovery to one peer and keep affinity separate from routing.

A cached URL is only a preference among *current* candidates. It can never
grant access to another gateway or carry an implicit second peer hop.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

from ..http_transport import direct_opener

HOP = "X-Chimera-OpenAI-Hop"
_PREFIX = "/v1/openai"
_MAX_MODELS = 4096
_MAX_BYTES = 2 * 1024 * 1024
_BUILTINS = (
    ("chimera-vsa-embed-256", "chimera-vgpu-avx2"),
    ("chimera-cuda-embed", "chimera-colab-elastic"),
    ("chimera-colab-elastic", "chimera-colab-elastic"),
)


def _headers(headers: Any) -> dict[str, str]:
    # urllib re-cases OpenAI on the wire. The mapping used by the background
    # worker, unlike HTTPMessage, has no case-insensitive lookup.
    wanted = {"authorization", HOP.lower(), "x-chimera-upstream"}
    return {k.lower(): str(v) for k, v in headers.items() if k.lower() in wanted}


def _loopback(name: str) -> bool:
    if name.rstrip(".").lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified or bool(
        getattr(address, "ipv4_mapped", None) and address.ipv4_mapped.is_loopback
    )


def discover(host: Any, headers: Any, model: str) -> list[tuple[str, dict[str, str]]]:
    hdr = _headers(headers)
    forwarded = HOP.lower() in hdr
    daemon = host.daemon
    bind, port = daemon.http_addr
    routes: list[tuple[str, dict[str, str]]] = []
    seen: set[str] = set()
    peer = ""
    if not host.ephemeral and daemon.config.peer_ipv4:
        try:
            edge = (daemon.active_edge_peer_base() or "").strip().rstrip("/")
            if edge:
                peer = edge + _PREFIX
        except (OSError, ValueError, RuntimeError):
            pass

    def add(base: str, *, remote: bool = False) -> None:
        base = base.strip().rstrip("/")
        if not base or base in seen:
            return
        try:
            u = urllib.parse.urlsplit(base)
            name = u.hostname
            target = u.port or (443 if u.scheme == "https" else 80)
        except ValueError:
            return
        if u.scheme not in ("http", "https") or not name or u.query or u.fragment or u.username is not None:
            return
        if target == port and (_loopback(name) or name == bind):
            return
        # An override or configured relay may alias the peer's conduit. Never
        # let it shadow the marked candidate, including when the peer changed.
        if base == peer or u.path.rstrip("/") == _PREFIX:
            remote = True
        if remote and forwarded:
            return
        seen.add(base)
        routes.append((base, {HOP: "1"} if remote else {}))

    override = hdr.get("x-chimera-upstream", "").strip().rstrip("/")
    if not forwarded and override and host._is_loopback_http_url(override):
        add(override)
    pinned = len(routes)
    try:
        apps = host.registry.list_apps()
    except (OSError, ValueError, RuntimeError):
        apps = ()
    for app in apps:
        try:
            app_port = int(app.get("port") or 0)
            roles = {str(x).lower() for k in ("needs", "capabilities") for x in app.get(k) or ()}
            adapter = app.get("adapter")
            if isinstance(adapter, dict):
                roles.add(str(adapter.get("role") or "").lower())
            if roles & {"openai", "openai-gateway", "llm-gateway", "openai_gateway"} and 0 < app_port <= 65535:
                add(f"http://127.0.0.1:{app_port}")
        except (AttributeError, ValueError, TypeError):
            continue
    add(str(getattr(daemon.config, "tquota_relay_url", "") or "http://127.0.0.1:12500"))
    if peer and not forwarded:
        add(peer, remote=True)

    if model:
        with host._openai_models_lock:
            cached = host._openai_model_routes.get(model)
        if cached and time.monotonic() < cached[1]:
            for i, (url, _) in enumerate(routes):
                if url == cached[0]:
                    if i > pinned:
                        # Move the whole route. Keeping the hop marker is essential.
                        routes.insert(pinned, routes.pop(i))
                    break
    return routes


def _scan(host: Any, hdr: dict[str, str]) -> tuple[list[dict], dict[str, tuple[str, float]]]:
    models = [{"id": name, "object": "model", "owned_by": owner} for name, owner in _BUILTINS]
    seen = {m["id"] for m in models}
    routes: dict[str, tuple[str, float]] = {}
    opener = direct_opener()
    expires = time.monotonic() + 180.0
    for base, extra in host._discover_openai_gateways(hdr):
        url = base + ("/models" if base.endswith("/v1") else "/v1/models")
        headers = dict(extra)
        if hdr.get("authorization"):
            headers["Authorization"] = hdr["authorization"]
        try:
            request = urllib.request.Request(url, headers=headers, method="GET")
            with opener.open(request, timeout=2.5) as response:
                raw = response.read(_MAX_BYTES + 1)
            if len(raw) > _MAX_BYTES:
                continue
            obj = json.loads(raw)
            if not isinstance(obj, dict) or not isinstance(obj.get("data"), list):
                continue
            for item in obj["data"]:
                mid = item.get("id") if isinstance(item, dict) else None
                if not isinstance(mid, str) or not mid or len(mid) > 512 or mid in seen:
                    continue
                # First hit wins, so a peer advertising the same models as
                # the local origin cannot reverse local precedence.
                seen.add(mid)
                models.append(item)
                routes[mid] = (base, expires)
                if len(models) >= _MAX_MODELS:
                    return models, routes
        except (OSError, ValueError, RecursionError, http.client.HTTPException):
            continue
    return models, routes


def catalog(host: Any, headers: Any) -> tuple[int, dict[str, Any]]:
    hdr = _headers(headers)

    def reply(models, state):
        return 200, {"object": "list", "data": models, "chimera_cache": state}

    # A forwarded query must never return another peer's models or prime
    # the merged cache. An override is scoped to the requesting caller.
    if HOP.lower() in hdr or hdr.get("x-chimera-upstream"):
        return reply(_scan(host, hdr)[0], "local_only" if HOP.lower() in hdr else "override")

    with host._openai_models_lock:
        age = time.monotonic() - host._openai_models_ts
        cached = list(host._openai_models_cache)
        if cached and age < 60.0:
            return reply(cached, "fresh")
        if host._openai_models_refreshing:
            if cached and age < 300.0:
                return reply(cached, "stale_revalidating")
            return 503, {"error": "model_discovery_busy"}
        host._openai_models_refreshing = True

    def refresh():
        try:
            models, routes = _scan(host, hdr)
            with host._openai_models_lock:
                if routes or not host._openai_models_cache or age >= 300.0:
                    host._openai_model_routes = routes
                    host._openai_models_cache = models
                    host._openai_models_ts = time.monotonic()
            return models
        finally:
            with host._openai_models_lock:
                host._openai_models_refreshing = False

    if cached and age < 300.0:
        try:
            threading.Thread(target=refresh, daemon=True, name="chimera-models-swr").start()
        except RuntimeError:
            with host._openai_models_lock:
                host._openai_models_refreshing = False
            return reply(cached, "stale")
        return reply(cached, "stale_revalidating")
    return reply(refresh(), "refreshed")
