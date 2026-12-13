"""Signed heartbeats and request/reply transport using only operator-enrolled origins."""

from __future__ import annotations

import threading
import time
from urllib.parse import urlsplit

from . import Rejected, fields, number
from .capability import LEASE_SECONDS
from .wire import exchange
from .workers import WorkerGroup


def validated_tensor(t):
    required = ("os", "arch", "cpu_threads", "cpu_score", "gpu_tier", "vram_gb", "disk_tier", "power",
                "net", "tools", "free_ram_gb", "cpu_pct", "ram_pct", "idle_s", "uptime_s", "sandbox")
    fields(t, required, ("temp_c",))
    if t.get("temp_c") is not None:
        number(t["temp_c"], -100, 300, "temp_c")
    for k in ("os", "arch", "gpu_tier", "disk_tier", "power", "net"):
        if not isinstance(t[k], str) or not 0 < len(t[k]) <= 64:
            raise Rejected("invalid_beacon_" + k)
    for k in ("cpu_threads", "cpu_score", "free_ram_gb", "uptime_s"):
        number(t[k], 0, 10**12, k)
    for k in ("cpu_pct", "ram_pct"):
        if t[k] is not None:
            number(t[k], 0, 100, k)
    for k in ("vram_gb", "idle_s"):
        if t[k] is not None:
            number(t[k], 0, 10**12, k)
    if (type(t["sandbox"]) is not bool or not isinstance(t["tools"], list) or len(t["tools"]) > 64
            or any(not isinstance(k, str) or len(k) > 64 for k in t["tools"])):
        raise Rejected("invalid_beacon_tools")
    return t


class PeerLink:
    def __init__(self, service):
        self.s = service
        self.stop = threading.Event()
        self.pool = WorkerGroup(8, "genesis-peer")
        self.active = {}
        self.last_attempt = {}
        self.consecutive_failures = {}
        self.last_route_kind = {}
        self._routes_lock = threading.Lock()
        self.thread = threading.Thread(target=self._loop, name="genesis-leases", daemon=True)
        self.thread.start()

    def _resolve_phantom_origin(self, pin):
        resolver = self.s.phantom_route_resolver
        if pin["ring"] != 1 or not pin["url"].startswith("http://") or not callable(resolver):
            return None
        try:
            origin = resolver(dict(pin))
            if not isinstance(origin, str):
                return None
            parsed = urlsplit(origin)
            port = parsed.port
            if port and origin in (f"http://127.0.0.1:{port}", f"http://[::1]:{port}"):
                return origin
        except (RuntimeError, ValueError, OSError):
            pass
        return None

    def _exchange_peer(self, pin, wire, timeout):
        endpoint = "/v1/genesis/peer"
        phantom = self._resolve_phantom_origin(pin)
        if phantom:
            try:
                return exchange(phantom + endpoint, body=wire, timeout=timeout), "phantom"
            except Rejected as exc:
                if str(exc) != "peer_unavailable":
                    raise
        origin = pin["url"]
        if self.s.discovery and not origin.startswith("https://"):
            origin = self.s.discovery.route(pin)
        if origin == phantom:
            raise Rejected("peer_unavailable", 503)
        route = "direct" if origin == pin["url"] else "discovery"
        return exchange(origin + endpoint, body=wire, timeout=timeout), route

    def _note_route(self, key, route):
        with self._routes_lock:
            self.last_route_kind.pop(key, None)
            self.last_route_kind[key] = route
            if len(self.last_route_kind) > 512:
                del self.last_route_kind[next(iter(self.last_route_kind))]

    def route_snapshot(self):
        with self._routes_lock:
            return dict(self.last_route_kind)

    def call(self, key, action, payload, timeout=2):
        if self.s.mode != "federated":
            raise Rejected("federation_off", 403)
        pin = self.s.auth.pin(key)
        if pin["ring"] == 3:
            raise Rejected("spore_source_only", 403)
        wire, nonce = self.s.auth.seal(key, action, payload)
        try:
            response, route = self._exchange_peer(pin, wire, timeout)
        except Rejected as exc:
            if (str(exc) != "peer_unavailable" or pin["ring"] != 1 or action == "relay"
                    or pin["url"].startswith("https://")):
                raise
            response, route = self._via_hub(key, wire, timeout), "hub"
        _, msg = self.s.auth.unseal(response, expected_peer=key, reply_to=nonce)
        if msg["action"] != action or self.s.mode != "federated":
            raise Rejected("peer_response_context", 403)
        self._note_route(key, route)
        result = msg["body"]
        if "error" in result:
            status = result.get("status", 502)
            raise Rejected(str(result["error"])[:128], status if status in (400,403,404,409,413,422,429,503,504) else 502)
        return result

    def _via_hub(self, destination, wire, timeout):
        hubs = self.s.members.elect(self.s.rows())
        for key in (hubs["primary"], hubs["standby"]):
            if key and key not in (self.s.auth.id, destination):
                try:
                    result = self.call(key, "relay", {"destination": destination, "wire": wire,
                                                      "timeout": timeout}, timeout + 0.5)
                    return fields(result, ("wire",))["wire"]
                except Rejected as exc:
                    if str(exc) != "peer_unavailable":
                        raise
        raise Rejected("peer_unavailable", 503)

    def forward(self, caller, payload):
        fields(payload, ("destination", "wire", "timeout"))
        target = self.s.auth.pin(payload["destination"])
        wire = fields(payload["wire"], ("sender", "box"))
        timeout = number(payload["timeout"], 0.05, 18, "relay_timeout")
        hubs = self.s.members.elect(self.s.rows())
        if (caller["ring"] != 1 or target["ring"] != 1 or target["key"] == caller["key"] or
                wire["sender"] != caller["key"] or self.s.auth.id not in (hubs["primary"], hubs["standby"])):
            raise Rejected("personal_hub_required", 403)
        response, route = self._exchange_peer(target, wire, timeout)
        self._note_route(target["key"], route)
        return {"wire": response}

    def _peer_interval(self, key, base_renew):
        fails = int(self.consecutive_failures.get(key, 0))
        if fails <= 1:
            return base_renew
        # Exponential backoff (2s -> 4s -> 8s -> 16s -> 30s) prevents offline peers
        # from hammering Tailscale/reverse tunnels and spawning tens of thousands of threads.
        return min(30.0, max(base_renew, 2.0 * (2 ** min(fails - 2, 4))))

    def heartbeat(self, pin):
        key = pin["key"]
        from ..tailnet_presence import known_offline

        if known_offline(pin.get("url", "")) and not self._resolve_phantom_origin(pin):
            self._note_route(key, "offline")
            return
        start = time.monotonic()
        try:
            res = self.call(key, "heartbeat", self.s.beacon(pin), timeout=0.65)
            self.accept(pin, res, (time.monotonic() - start) * 1000)
            self.consecutive_failures.pop(key, None)
        except Exception:
            self.consecutive_failures[key] = min(int(self.consecutive_failures.get(key, 0)) + 1, 16)
            raise

    def accept(self, pin, data, rtt):
        fields(data, ("name", "tensor", "grant"), ("friction",) if pin["ring"] == 1 else ())
        if pin["ring"] == 1 and "friction" in data:
            self.s.evolution.hear(pin["key"], data["friction"])
        grant = data["grant"]
        if pin["ring"] == 2:
            g = self.s.auth.verify(grant, "project-grant", pin["key"])
            if (g["subject"] != self.s.auth.id or g["project"] != pin["project"]
                    or g["expires"] < time.time()):
                raise Rejected("invalid_project_grant", 403)
            number(g["memory_mib"], 1, 32, "memory_mib")
            number(g["fuel"], 1000, 10000000, "fuel")
        self.s.members.heard(pin, data["name"], validated_tensor(data["tensor"]), rtt, grant)

    def _loop(self):
        delay = 0.15
        next_maintenance = 0.0
        while not self.stop.wait(delay):
            self.active = {k: f for k, f in self.active.items() if not f.done()}
            try:
                now = time.monotonic()
                if now >= next_maintenance:
                    self.s.maintenance()
                    next_maintenance = now + 0.15
                if self.s.mode != "federated":
                    delay = 0.15
                    continue
                pins = [p for p in self.s.auth.peers() if p["ring"] != 3]
                # Refill an eight-slot pool more frequently on larger meshes. Space individual
                # renewals out so that a healthy group cannot starve a newly enrolled peer.
                delay = 0.04 if len(pins) > 16 else 0.15
                renew = max(0.6, min(1.1, len(pins) / 80))
                with self.s.members.lock:
                    live = {k for k, v in self.s.members.seen.items() if now - v["at"] < LEASE_SECONDS}
                cold = sum(k not in live for k in self.active)
                due = (p for p in pins if p["key"] not in self.active and
                       now - self.last_attempt.get(p["key"], -1e12) >= self._peer_interval(p["key"], renew))
                for pin in sorted(due, key=lambda p: self.last_attempt.get(p["key"], -1e12)):
                    if len(self.active) >= self.pool.size:
                        break
                    key = pin["key"]
                    if key not in live and live and cold >= 3:
                        continue
                    self.active[key] = self.pool.submit(self.heartbeat, pin)
                    self.last_attempt[key] = now
                    cold += key not in live
            except (Rejected, OSError, RuntimeError):
                continue

    def close(self):
        self.stop.set()
        self.thread.join()
        self.pool.close()
