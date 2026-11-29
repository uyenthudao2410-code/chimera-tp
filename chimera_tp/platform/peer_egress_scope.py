"""Receiver-owned destinations for Egress connections arriving through PHANTOM."""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urlsplit, urlunsplit


@dataclass(frozen=True)
class _Origin:
    scheme: str
    host: str
    port: int

    @property
    def authority(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"


def _destination(url: str):
    if not isinstance(url, str) or any(ord(c) <= 32 or ord(c) == 127 for c in url):
        raise ValueError("invalid peer destination")
    if "\\" in url or "#" in url:
        raise ValueError("invalid peer destination")
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or parsed.username is not None or parsed.password is not None:
        raise ValueError("expected an HTTP origin without credentials")
    host = parsed.hostname
    if not host or "%" in host:
        raise ValueError("expected an IP literal or localhost")
    address = ip_address("127.0.0.1" if host == "localhost" else host)
    if address.is_unspecified or address.is_multicast:
        raise ValueError("expected a unicast address")
    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    if port == 0:
        raise ValueError("invalid port")
    return _Origin(parsed.scheme, str(address), port), parsed


class PeerEgressScope:
    """Routes come from this node's configuration. App headers do not grant access."""

    def __init__(self, origins: dict[str, str], discovery_port: int):
        if not isinstance(origins, dict) or not 0 < discovery_port <= 65535:
            raise ValueError("invalid peer Egress configuration")
        self.discovery_port = discovery_port
        self._origins: dict[_Origin, str] = {}
        for name, url in origins.items():
            origin, parsed = _destination(url)
            if not isinstance(name, str) or not name.isascii() or not name.replace("-", "").replace("_", "").isalnum():
                raise ValueError("invalid application name")
            if parsed.path not in ("", "/") or "?" in url or origin.port == discovery_port:
                raise ValueError("expected an application origin distinct from discovery")
            if origin in self._origins:
                raise ValueError("multiple applications specify the same origin")
            self._origins[origin] = name

    def prepare(self, handler, method: str) -> bool:
        """Validate the target before reading request data or selecting an upstream."""
        target = handler.path
        tunneled = method == "CONNECT"
        try:
            if tunneled and any(c in target for c in "/?#"):
                return False
            origin, parsed = _destination("https://" + target if tunneled else target)
        except (TypeError, ValueError):
            return False

        discovery = origin.port == self.discovery_port
        if discovery:
            if (method not in {"GET", "HEAD"} or origin.host not in {"127.0.0.1", "::1"}
                    or origin.scheme != "http" or parsed.path != "/.well-known/chimera.json" or "?" in target):
                return False
            app = "discovery"
        else:
            app = self._origins.get(origin)
            if app is None:
                return False

        headers = handler.headers
        lengths = headers.get_all("Content-Length") or []
        if (headers.get("Transfer-Encoding") is not None or len(lengths) > 1
                or any(not size.isascii() or not size.isdigit() or len(size) > 18 for size in lengths)):
            return False
        if (discovery or tunneled) and any(int(size) for size in lengths):
            return False
        for key in tuple(headers):
            lower = key.lower()
            if lower in {"host", "proxy-authorization", "forwarded"} or lower.startswith(("x-chimera-", "x-forwarded-")):
                del headers[key]
        headers["Host"] = origin.authority
        headers["X-Chimera-App"] = app
        if tunneled:
            handler.path = origin.authority
        else:
            headers["X-Chimera-Peer-Hop"] = "1"
            handler.path = urlunsplit((origin.scheme, origin.authority, parsed.path or "/", parsed.query, ""))
        if discovery:
            headers["X-Chimera-Bypass"] = "1"
        return True
