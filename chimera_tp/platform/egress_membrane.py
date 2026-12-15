"""CHIMERA-EGRESS + MEMBRANE: Loopback HTTP/HTTPS Proxy with Singleflight, TTL/ETag Cache, 429 Shield & Wire-Cassette."""

from __future__ import annotations

import collections
import hashlib
import http.client
import http.server
import ipaddress
import json
import math
import random
import re
import select
import socket
import ssl
import struct
import threading
import time
import urllib.parse
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable

from ..listener_activation import http_listener
from .egress_body import StreamingResponse, read_response


_DEFAULT_DNS_RESOLVERS: tuple[str, ...] = ("8.8.8.8", "1.1.1.1", "9.9.9.9")


def _is_ip_literal(host: str) -> bool:
    h = host.strip("[]")
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        return False


SOVEREIGN_DIRECT_DOMAINS: tuple[str, ...] = (
    "google.com",
    "googleapis.com",
    "gstatic.com",
    "firebaseio.com",
    "firebaseapp.com",
    "gvt1.com",
    "googleusercontent.com",
)


def is_sovereign_direct_host(host: str) -> bool:
    """Return True for identity/AI domains that must stay pinned to direct local ISP (never peer-hop)."""
    h = str(host or "").strip().lower().strip("[]").rstrip(".")
    if not h:
        return False
    return any(h == dom or h.endswith("." + dom) for dom in SOVEREIGN_DIRECT_DOMAINS)


def _is_local_host(host: str) -> bool:
    h = host.strip().lower().strip("[]")
    return (
        h in ("localhost", "127.0.0.1", "::1", "0.0.0.0")
        or h.startswith("127.")
        or h.endswith(".local")
        or h.endswith(".chimera.local")
    )


def _build_dns_a_query(hostname: str, txid: int) -> bytes:
    """Build a minimal RFC 1035 DNS Type-A (IPv4) query packet (zero dependencies)."""
    header = struct.pack("!HHHHHH", txid & 0xFFFF, 0x0100, 1, 0, 0, 0)
    labels: list[bytes] = []
    for part in hostname.strip(".").split("."):
        try:
            b = part.encode("idna")[:63]
        except UnicodeError:
            b = part.encode("ascii", errors="ignore")[:63]
        if b:
            labels.append(bytes([len(b)]) + b)
    return header + b"".join(labels) + b"\x00" + struct.pack("!HH", 1, 1)


def _skip_dns_name(packet: bytes, offset: int) -> int:
    n = len(packet)
    jumps = 0
    while offset < n and jumps < 16:
        length = packet[offset]
        if length == 0:
            return offset + 1
        if (length & 0xC0) == 0xC0:
            return offset + 2 if offset + 2 <= n else n
        offset += 1 + length
        jumps += 1
    return n


def _parse_dns_a_response(packet: bytes, expected_txid: int) -> tuple[list[str], int]:
    """Parse IPv4 A records and minimum TTL from an RFC 1035 UDP response."""
    if len(packet) < 12:
        return [], 0
    txid, flags, qdcount, ancount, _, _ = struct.unpack("!HHHHHH", packet[:12])
    if txid != (expected_txid & 0xFFFF):
        return [], 0
    if (flags & 0x8000) == 0 or (flags & 0x000F) != 0:
        return [], 0
    off = 12
    for _ in range(qdcount):
        off = _skip_dns_name(packet, off) + 4
        if off > len(packet):
            return [], 0
    ips: list[str] = []
    min_ttl = 300
    for _ in range(ancount):
        off = _skip_dns_name(packet, off)
        if off + 10 > len(packet):
            break
        rtype, rclass, ttl, rdlen = struct.unpack("!HHIH", packet[off : off + 10])
        off += 10
        if off + rdlen > len(packet):
            break
        if rtype == 1 and rclass == 1 and rdlen == 4:
            ip_str = socket.inet_ntoa(packet[off : off + 4])
            if ip_str not in ips:
                ips.append(ip_str)
            if ttl > 0:
                min_ttl = min(min_ttl, max(30, min(600, int(ttl))))
        off += rdlen
    return ips, min_ttl


class _MultiDnsHarvester:
    """Zero-subprocess, select-multiplexed multi-resolver Anycast PoP harvester."""

    def __init__(
        self,
        resolvers: tuple[str, ...] = _DEFAULT_DNS_RESOLVERS,
        *,
        timeout_s: float = 0.28,
        max_entries: int = 256,
        custom_resolver: Callable[[str], list[str]] | None = None,
    ) -> None:
        self.resolvers = tuple(resolvers)
        self.timeout_s = max(0.05, float(timeout_s))
        self.max_entries = max(16, int(max_entries))
        self.custom_resolver = custom_resolver
        self._lock = threading.Lock()
        self._cache: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()

    def _query_udp_resolvers(self, host: str) -> tuple[list[str], int]:
        if not self.resolvers:
            return [], 300
        socks: list[socket.socket] = []
        txids: dict[socket.socket, int] = {}
        ips: list[str] = []
        min_ttl = 300
        try:
            for resolver in self.resolvers:
                try:
                    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    s.setblocking(False)
                    txid = random.randint(1, 65534)
                    pkt = _build_dns_a_query(host, txid)
                    s.sendto(pkt, (resolver, 53))
                    socks.append(s)
                    txids[s] = txid
                except OSError:
                    continue
            if not socks:
                return [], 300
            pending = list(socks)
            deadline = time.monotonic() + self.timeout_s
            first_hit_at: float | None = None
            while pending:
                now = time.monotonic()
                rem = deadline - now
                if rem <= 0:
                    break
                # Once we already have >=2 distinct PoP IPs and waited 60ms after first hit, finish fast
                if first_hit_at is not None and len(ips) >= 2 and (now - first_hit_at) >= 0.06:
                    break
                rlist, _, _ = select.select(pending, [], [], min(rem, 0.05))
                if not rlist:
                    continue
                for s in rlist:
                    try:
                        data, _ = s.recvfrom(2048)
                    except OSError:
                        pending.remove(s)
                        continue
                    parsed_ips, ttl = _parse_dns_a_response(data, txids.get(s, 0))
                    if parsed_ips:
                        if first_hit_at is None:
                            first_hit_at = time.monotonic()
                        for ip in parsed_ips:
                            if ip not in ips:
                                ips.append(ip)
                        if ttl > 0:
                            min_ttl = min(min_ttl, ttl)
                    if s in pending:
                        pending.remove(s)
        finally:
            for s in socks:
                try:
                    s.close()
                except OSError:
                    pass
        return ips, min_ttl

    def resolve(self, host: str, port: int = 443) -> list[str]:
        h = str(host or "").strip().lower().strip("[]")
        if not h:
            return []
        if _is_ip_literal(h):
            return [h]
        now = time.monotonic()
        with self._lock:
            entry = self._cache.get(h)
            if entry is not None and now < float(entry["expires_at"]):
                self._cache.move_to_end(h)
                return list(entry["ips"])

        ips: list[str] = []
        ttl = 300
        if self.custom_resolver is not None:
            try:
                for ip in self.custom_resolver(h) or []:
                    if ip and ip not in ips:
                        ips.append(str(ip))
            except Exception:
                pass
        else:
            if not _is_local_host(h):
                udp_ips, udp_ttl = self._query_udp_resolvers(h)
                ips.extend(udp_ips)
                ttl = min(ttl, max(60, udp_ttl))
            # Always merge OS resolver (handles /etc/hosts, intranet DNS, IPv4 fallback)
            try:
                infos = socket.getaddrinfo(h, port, socket.AF_INET, socket.SOCK_STREAM)
                for info in infos:
                    ip = str(info[4][0])
                    if ip not in ips:
                        ips.append(ip)
            except OSError:
                pass

        if ips:
            with self._lock:
                self._cache[h] = {"ips": list(ips), "expires_at": now + max(60.0, float(ttl))}
                self._cache.move_to_end(h)
                while len(self._cache) > self.max_entries:
                    self._cache.popitem(last=False)
        return ips


class _PopBandit:
    """Per-(host, ip) UCB1 Bandit with circuit-breaker cooldown & LRU Prefix-to-PoP sticky pinning."""

    def __init__(self, max_arms: int = 512, max_pins: int = 256, pin_ttl_s: float = 600.0) -> None:
        self._lock = threading.Lock()
        self._max_arms = max(32, int(max_arms))
        self._max_pins = max(16, int(max_pins))
        self._pin_ttl_s = max(10.0, float(pin_ttl_s))
        self._arms: collections.OrderedDict[tuple[str, str], dict[str, Any]] = collections.OrderedDict()
        self._pins: collections.OrderedDict[tuple[str, str], tuple[str, float]] = collections.OrderedDict()

    @staticmethod
    def _norm_sticky_key(sticky_key: str) -> str:
        s = str(sticky_key or "").strip()
        if not s:
            return ""
        return hashlib.blake2s(s.encode("utf-8", errors="ignore"), digest_size=8).hexdigest()

    def pin(self, host: str, sticky_key: str, ip: str) -> None:
        sk = self._norm_sticky_key(sticky_key)
        if not sk or not ip:
            return
        pkey = (str(host).lower(), sk)
        exp = time.monotonic() + self._pin_ttl_s
        with self._lock:
            self._pins[pkey] = (str(ip), exp)
            self._pins.move_to_end(pkey)
            while len(self._pins) > self._max_pins:
                self._pins.popitem(last=False)

    def get_pin(self, host: str, sticky_key: str) -> str | None:
        sk = self._norm_sticky_key(sticky_key)
        if not sk:
            return None
        pkey = (str(host).lower(), sk)
        now = time.monotonic()
        with self._lock:
            ent = self._pins.get(pkey)
            if ent is None:
                return None
            ip, exp = ent
            if now >= exp:
                self._pins.pop(pkey, None)
                return None
            # Sliding refresh on active sticky pin
            self._pins[pkey] = (ip, now + self._pin_ttl_s)
            self._pins.move_to_end(pkey)
            return ip

    def is_circuit_open(self, host: str, ip: str) -> bool:
        key = (str(host).lower(), str(ip))
        now = time.monotonic()
        with self._lock:
            arm = self._arms.get(key)
            return bool(arm is not None and now < float(arm.get("cooldown_until", 0.0)))

    def pin_snapshot(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            out: list[dict[str, Any]] = []
            for (h, sk), (ip, exp) in list(self._pins.items()):
                rem = max(0.0, exp - now)
                if rem <= 0:
                    self._pins.pop((h, sk), None)
                    continue
                arm = self._arms.get((h, ip))
                circuit = "OPEN" if (arm is not None and now < float(arm.get("cooldown_until", 0.0))) else "CLOSED"
                out.append({"host": h, "sticky_hash": sk, "ip": ip, "ttl_rem_s": round(rem, 1), "circuit": circuit})
            return out

    def record(self, host: str, ip: str, ok: bool, ms: float, *, route: str = "direct") -> None:
        key = (str(host).lower(), str(ip))
        now = time.monotonic()
        with self._lock:
            arm = self._arms.get(key)
            if arm is None:
                arm = {
                    "host": key[0],
                    "ip": key[1],
                    "route": route,
                    "attempts": 0,
                    "ok": 0,
                    "fails": 0,
                    "consec_fails": 0,
                    "ewma_ms": max(1.0, float(ms)),
                    "last_ms": round(float(ms), 2),
                    "cooldown_until": 0.0,
                    "updated_at": now,
                }
                self._arms[key] = arm
            self._arms.move_to_end(key)
            arm["attempts"] += 1
            arm["last_ms"] = round(float(ms), 2)
            arm["updated_at"] = now
            if ok:
                arm["ok"] += 1
                arm["consec_fails"] = 0
                arm["cooldown_until"] = 0.0
                if arm["ok"] == 1:
                    arm["ewma_ms"] = max(1.0, float(ms))
                else:
                    arm["ewma_ms"] = 0.7 * float(arm["ewma_ms"]) + 0.3 * max(1.0, float(ms))
            else:
                arm["fails"] += 1
                arm["consec_fails"] += 1
                backoff = min(120.0, 15.0 * (2 ** min(3, arm["consec_fails"] - 1)))
                arm["cooldown_until"] = now + backoff
            while len(self._arms) > self._max_arms:
                self._arms.popitem(last=False)

    def rank(self, host: str, ips: list[str]) -> list[str]:
        h = str(host).lower()
        now = time.monotonic()
        with self._lock:
            total_n = max(1, sum(int(self._arms[(h, ip)]["attempts"]) for ip in ips if (h, ip) in self._arms))
            healthy: list[tuple[float, str]] = []
            cooled: list[tuple[float, str]] = []
            for ip in ips:
                arm = self._arms.get((h, ip))
                if arm is None:
                    # Slight exploration bonus so newly discovered PoPs are tested early
                    healthy.append((1.15, ip))
                    continue
                if now < float(arm["cooldown_until"]):
                    cooled.append((float(arm["cooldown_until"]), ip))
                    continue
                n = max(1, int(arm["attempts"]))
                succ = float(arm["ok"]) / n
                ewma = max(1.0, float(arm["ewma_ms"]))
                ucb = succ * (100.0 / (100.0 + ewma)) + 0.30 * math.sqrt(math.log(total_n + 1.0) / n)
                healthy.append((ucb, ip))
        healthy.sort(key=lambda x: x[0], reverse=True)
        cooled.sort(key=lambda x: x[0])
        return [ip for _, ip in healthy] + [ip for _, ip in cooled]

    def rank_with_pin(self, host: str, ips: list[str], sticky_key: str = "") -> tuple[list[str], str, str]:
        """Rank PoPs while honoring live Prefix-to-PoP sticky pins when their circuit is CLOSED.

        Returns (ordered_ips, pin_state, pinned_ip) where pin_state in {'NONE', 'SET', 'HIT', 'FAILOVER'}.
        """
        ranked = self.rank(host, ips)
        sk = self._norm_sticky_key(sticky_key)
        if not sk or not ranked:
            return ranked, "NONE", ""
        pinned = self.get_pin(host, sticky_key)
        if pinned is None:
            return ranked, "SET", ""
        if pinned in ranked and not self.is_circuit_open(host, pinned):
            ordered = [pinned] + [ip for ip in ranked if ip != pinned]
            return ordered, "HIT", pinned
        return ranked, "FAILOVER", ""

    def snapshot(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            out: list[dict[str, Any]] = []
            for arm in self._arms.values():
                n = max(1, int(arm["attempts"]))
                succ = float(arm["ok"]) / n
                ewma = max(1.0, float(arm["ewma_ms"]))
                cd_rem = max(0.0, float(arm["cooldown_until"]) - now)
                out.append(
                    {
                        "host": arm["host"],
                        "ip": arm["ip"],
                        "route": arm["route"],
                        "attempts": arm["attempts"],
                        "ok": arm["ok"],
                        "fails": arm["fails"],
                        "success_pct": round(succ * 100.0, 1),
                        "ewma_ms": round(ewma, 2),
                        "last_ms": arm["last_ms"],
                        "cooldown_rem_s": round(cd_rem, 1),
                        "circuit": "OPEN" if cd_rem > 0 else "CLOSED",
                    }
                )
            return sorted(out, key=lambda x: (x["circuit"] == "OPEN", -x["success_pct"], x["ewma_ms"]))


class _EgressPurityMatrix:
    """Bounded 2D (account_hash, egress_lane) upstream purity & circuit tracker.

    Strictly honors SOVEREIGN_DIRECT_DOMAINS: Google/Antigravity hosts are ALWAYS
    forced to 'direct' local ISP and never pinned/rerouted onto alternate egress lanes.
    """

    def __init__(self, max_entries: int = 128) -> None:
        self._max_entries = max(16, int(max_entries))
        self._lock = threading.Lock()
        self._entries: collections.OrderedDict[tuple[str, str], dict[str, Any]] = collections.OrderedDict()
        self._preferred_lane: dict[str, str] = {}
        self._lane_circuit_until: dict[str, float] = {}

    @staticmethod
    def _hash_account(account_key: str) -> str:
        raw = str(account_key or "").strip()
        if not raw:
            return "anon"
        return hashlib.blake2s(raw.encode("utf-8"), digest_size=8).hexdigest()

    @staticmethod
    def _norm_lane(lane: str) -> str:
        s = re.sub(r"[^a-z0-9._:-]+", "_", str(lane or "direct").strip().lower()).strip("_")
        return s[:48] or "direct"

    def record(
        self,
        account_key: str,
        egress_lane: str,
        verdict: str,
        *,
        host: str = "chatgpt.com",
        quarantine_ttl_s: float = 1800.0,
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = time.monotonic() if now is None else float(now)
        if is_sovereign_direct_host(host):
            return {
                "recorded": False,
                "sovereign_direct_forced": True,
                "lane": "direct",
                "reason": "sovereign_direct_domain_pinned",
            }
        acc_h = self._hash_account(account_key)
        lane = self._norm_lane(egress_lane)
        v = str(verdict or "unverified").strip().lower()
        key = (acc_h, lane)
        with self._lock:
            rec = self._entries.get(key)
            if rec is None:
                rec = {
                    "account_hash": acc_h,
                    "egress_lane": lane,
                    "verdict": "unverified",
                    "strikes": 0,
                    "quarantined_until": 0.0,
                    "updated_at": ts,
                }
            if v in ("confirmed_degraded_luna", "degraded", "degraded_luna"):
                rec["verdict"] = "confirmed_degraded_luna"
                rec["strikes"] = int(rec.get("strikes") or 0) + 1
                backoff_mult = min(8, 2 ** (rec["strikes"] - 1))
                rec["quarantined_until"] = ts + max(60.0, float(quarantine_ttl_s)) * backoff_mult
            elif v in ("confirmed_genuine", "genuine"):
                rec["verdict"] = "confirmed_genuine"
                rec["strikes"] = 0
                rec["quarantined_until"] = 0.0
                self._preferred_lane[acc_h] = lane
            else:
                rec["verdict"] = v
            rec["updated_at"] = ts
            self._entries[key] = rec
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
            return dict(rec)

    def open_lane_circuit(self, egress_lane: str, ttl_s: float = 1800.0, *, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else float(now)
        lane = self._norm_lane(egress_lane)
        with self._lock:
            self._lane_circuit_until[lane] = ts + max(30.0, float(ttl_s))

    def select_lane(
        self,
        account_key: str,
        candidate_lanes: list[str] | tuple[str, ...],
        *,
        host: str = "chatgpt.com",
        now: float | None = None,
    ) -> dict[str, Any]:
        if is_sovereign_direct_host(host):
            return {
                "lane": "direct",
                "reason": "sovereign_direct_forced",
                "sovereign_direct_forced": True,
                "all_quarantined": False,
            }
        ts = time.monotonic() if now is None else float(now)
        acc_h = self._hash_account(account_key)
        lanes = [self._norm_lane(x) for x in (candidate_lanes or ["direct"]) if str(x or "").strip()]
        if not lanes:
            lanes = ["direct"]
        with self._lock:
            preferred = self._preferred_lane.get(acc_h)
            if preferred and preferred in lanes:
                p_rec = self._entries.get((acc_h, preferred))
                p_open = float(self._lane_circuit_until.get(preferred, 0.0)) > ts
                if not p_open and (p_rec is None or float(p_rec.get("quarantined_until", 0.0)) <= ts):
                    return {
                        "lane": preferred,
                        "reason": "sticky_verified_lane",
                        "sovereign_direct_forced": False,
                        "all_quarantined": False,
                    }
            for lane in lanes:
                if float(self._lane_circuit_until.get(lane, 0.0)) > ts:
                    continue
                rec = self._entries.get((acc_h, lane))
                if rec is None or float(rec.get("quarantined_until", 0.0)) <= ts:
                    reason = "clean_verified_lane" if (rec and rec.get("verdict") == "confirmed_genuine") else "clean_candidate_lane"
                    return {
                        "lane": lane,
                        "reason": reason,
                        "sovereign_direct_forced": False,
                        "all_quarantined": False,
                    }
            return {
                "lane": lanes[0],
                "reason": "all_lanes_quarantined",
                "sovereign_direct_forced": False,
                "all_quarantined": True,
            }

    def snapshot(self, *, now: float | None = None) -> dict[str, Any]:
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            entries = []
            quarantined = 0
            genuine = 0
            for rec in self._entries.values():
                rem = max(0.0, float(rec.get("quarantined_until", 0.0)) - ts)
                is_q = rem > 0.0
                if is_q:
                    quarantined += 1
                elif rec.get("verdict") == "confirmed_genuine":
                    genuine += 1
                entries.append(
                    {
                        "account_hash": rec["account_hash"],
                        "egress_lane": rec["egress_lane"],
                        "verdict": rec["verdict"],
                        "strikes": rec["strikes"],
                        "quarantined": is_q,
                        "quarantine_rem_s": round(rem, 1),
                    }
                )
            open_circuits = {
                lane: round(until - ts, 1)
                for lane, until in self._lane_circuit_until.items()
                if until > ts
            }
            return {
                "tracked_pairs": len(entries),
                "genuine_pairs": genuine,
                "quarantined_pairs": quarantined,
                "sticky_accounts": len(self._preferred_lane),
                "open_lane_circuits": open_circuits,
                "entries": entries,
            }


def _tune_tcp_socket(sock: socket.socket) -> None:
    """Disable Nagle (TCP_NODELAY) and enable TCP keepalive for low-latency SSE/HTTP streaming."""
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        pass


def _sendall_nonblocking(sock: socket.socket, data: bytes, timeout_s: float = 10.0) -> None:
    """Safely drain all bytes on a non-blocking socket without raising BlockingIOError under burst load."""
    view = memoryview(data)
    sent = 0
    total = len(view)
    deadline = time.monotonic() + timeout_s
    while sent < total:
        try:
            n = sock.send(view[sent:])
            if n <= 0:
                raise ConnectionResetError("socket send returned 0")
            sent += n
        except (BlockingIOError, ssl.SSLWantWriteError):
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("non-blocking socket send timed out")
            _, wlist, elist = select.select([], [sock], [sock], min(rem, 0.25))
            if elist or not wlist:
                if time.monotonic() >= deadline:
                    raise TimeoutError("non-blocking socket write stalled")


def _socket_still_alive(sock: socket.socket) -> bool:
    """Verify an idle standby TCP socket has not been remotely closed (FIN/RST)."""
    try:
        err = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
        if err != 0:
            return False
        rlist, _, elist = select.select([sock], [], [sock], 0.0)
        if elist or rlist:
            # Unexpected data or EOF on an untouched standby socket -> discard
            return False
        return True
    except OSError:
        return False


_DLP_SECRET_RE = re.compile(
    r"(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9]{20,}|AIza[A-Za-z0-9_\-]{25,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)


_L7_ITEM_BYTES = 512 * 1024
_L7_CACHE_BYTES = 4 * 1024 * 1024
_L7_CACHE_ENTRIES = 128
_L7_MAX_COOLDOWNS = 128
_L7_SENSITIVE = frozenset({"authorization", "proxy-authorization", "cookie", "x-api-key", "x-auth-token",
                           "x-chimera-peer-auth", "x-chimera-token", "range"})
_L7_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_L7_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def _cooperative_host(value):
    if not isinstance(value, str) or len(value) > 254 or not value.isascii():
        return None
    host = value.lower().removesuffix(".")
    if "%" not in host:
        try:
            return str(ipaddress.ip_address(host))
        except ValueError:
            pass
    if all(_L7_HOST_LABEL.fullmatch(label) for label in host.split(".")):
        return host
    return None


def _public_unicast(value):
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip.sixtofour or ip.teredo or int(ip) >> 125 != 1:
            # Don't admit transition or translation addresses where the logical
            # upstream might be distinct from the public IPv6 address.
            return False
    return (ip.is_global and not (ip.is_multicast or ip.is_private or ip.is_loopback
                                  or ip.is_link_local or ip.is_reserved or ip.is_unspecified))


def _l7_directives(headers):
    return {item.partition("=")[0].strip(): item.partition("=")[2].strip(' \"')
            for name, value in headers if name == "cache-control" for item in value.lower().split(",")}


def _l7_retry_after(value):
    try:
        delay = float(value)
    except (ValueError, TypeError):
        try:
            delay = parsedate_to_datetime(value).timestamp() - time.time()
        except (ValueError, TypeError, AttributeError, OverflowError, OSError):
            delay = 30.0
    return min(600.0, max(5.0, delay)) if math.isfinite(delay) else 30.0


_HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "proxy-connection",
}


class _ProxyServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 128


class EgressMembraneProxy:
    """Bounded Zero-Weight (<16 MB cache) HTTP/HTTPS Egress Proxy with Singleflight + Cache + 429 Shield + Cassette."""

    def __init__(
        self,
        listen_host: str = "127.0.0.1",
        listen_port: int = 9781,
        cassettes_dir: Path | None = None,
        max_cache_bytes: int = 12 * 1024 * 1024,
        max_cache_entries: int = 384,
        default_ttl_s: float = 30.0,
        max_retries: int = 2,
        on_flow: Callable[..., Any] | None = None,
        on_activity: Callable[[str, bool, int], None] | None = None,
        *,
        dns_resolvers: tuple[str, ...] = _DEFAULT_DNS_RESOLVERS,
        custom_resolver: Callable[[str], list[str]] | None = None,
        hedge_delay_ms: float = 120.0,
        connect_attempt_timeout_s: float = 2.5,
        peer_proxy_resolver: Callable[[], str | None] | None = None,
        enable_standby_pool: bool = True,
        standby_ttl_s: float = 15.0,
        max_standby_sockets: int = 8,
        peer_hop_fuse: Callable[[], tuple[bool, str]] | None = None,
        max_peer_hop_tunnels: int = 8,
        peer_auth_secret: str | None = None,
        allow_private_peer_hop: bool = False,
        peer_hedge_delay_ms: float = 350.0,
    ) -> None:
        self.listen_host = listen_host
        self.requested_port = int(listen_port)
        self._via_name = f"chimera-{random.getrandbits(64):016x}"
        self.cassettes_dir = Path(cassettes_dir) if cassettes_dir else None
        if self.cassettes_dir:
            self.cassettes_dir.mkdir(parents=True, exist_ok=True)
        self.max_cache_bytes = int(max_cache_bytes)
        self.max_cache_entries = int(max_cache_entries)
        self.default_ttl_s = float(default_ttl_s)
        self.max_retries = int(max_retries)
        self.on_flow = on_flow
        self.on_activity = on_activity
        self.hedge_delay_s = max(0.01, float(hedge_delay_ms) / 1000.0)
        self.peer_hedge_delay_s = max(0.05, float(peer_hedge_delay_ms) / 1000.0)
        self.connect_attempt_timeout_s = max(0.2, float(connect_attempt_timeout_s))
        self.peer_proxy_resolver = peer_proxy_resolver
        self.peer_hop_fuse = peer_hop_fuse
        self.peer_auth_secret = peer_auth_secret
        self.allow_private_peer_hop = bool(allow_private_peer_hop)
        self._peer_hop_sem = threading.Semaphore(max(1, int(max_peer_hop_tunnels)))
        self.enable_standby_pool = bool(enable_standby_pool)
        self.standby_ttl_s = max(1.0, float(standby_ttl_s))
        self.max_standby_sockets = max(1, int(max_standby_sockets))

        self._dns = _MultiDnsHarvester(
            resolvers=dns_resolvers,
            custom_resolver=custom_resolver,
        )
        self._pop_bandit = _PopBandit()
        self._purity_matrix = _EgressPurityMatrix()
        self._standby_lock = threading.Lock()
        self._standby_pool: collections.OrderedDict[tuple[str, int], tuple[socket.socket, str, float]] = collections.OrderedDict()
        self._standby_warming: set[tuple[str, int]] = set()
        self._hot_hosts: dict[tuple[str, int], collections.deque[float]] = {}
        self._closed = False

        self._cache_lock = threading.Lock()
        self._cache: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._cache_bytes: int = 0

        self._sf_lock = threading.Lock()
        self._inflight: dict[str, dict[str, Any]] = {}

        self._l7_lock = threading.Lock()
        self._l7_capacity = threading.BoundedSemaphore(4)
        self._l7_cache = collections.OrderedDict()
        self._l7_bytes = 0
        self._l7_inflight = {}
        self._l7_cooldowns = collections.OrderedDict()
        self._l7_stats = dict.fromkeys(("requests", "hits", "etag_304", "coalesced", "cooldown_short_circuits",
                                       "dlp_blocked", "blocked_targets", "errors"), 0)

        self._stats_lock = threading.Lock()
        self._stats: dict[str, Any] = {
            "requests_total": 0,
            "cache_hits": 0,
            "etag_revalidated": 0,
            "coalesced_hits": 0,
            "retries_rescued": 0,
            "bypass_count": 0,
            "connect_tunnels": 0,
            "hedged_races": 0,
            "hedged_rescues": 0,
            "pop_failovers": 0,
            "standby_hits": 0,
            "peer_egress_rescues": 0,
            "peer_dual_hedges": 0,
            "peer_fuse_rejects": 0,
            "sticky_pin_hits": 0,
            "sticky_pin_sets": 0,
            "sticky_pin_failovers": 0,
            "errors": 0,
            "bytes_saved": 0,
            "bytes_served": 0,
            "cassettes_recorded": 0,
            "dlp_blocked": 0,
            "sovereign_direct_pins": 0,
            "http_429_observed": 0,
            "blind_429_retries_suppressed": 0,
            "circuit_429_short_circuits": 0,
            "hit_ms_sum": 0.0,
            "miss_ms_sum": 0.0,
            "miss_count": 0,
            "per_app": {},
        }
        self._domains: dict[str, dict[str, Any]] = {}
        self._domain_429_cooldown_until: dict[str, float] = {}
        self.sovereign_429_cooldown_s: float = 30.0
        self.dlp_enabled: bool = True
        self.dlp_allow_hosts: set[str] = {"127.0.0.1", "localhost", "::1", "api.github.com", "api.openai.com", "generativelanguage.googleapis.com"}

        self._httpd: _ProxyServer | None = None
        self._peer_httpd: _ProxyServer | None = None
        self._managed_http = None
        self._thread: threading.Thread | None = None
        self.addr: tuple[str, int] = (listen_host, 0)

    @property
    def peer_ingress(self) -> tuple[int, int] | None:
        if self._peer_httpd is None:
            return None
        return self.addr[1], self._peer_httpd.server_port

    def start(self, *, peer_scope=None, managed_http=None) -> "EgressMembraneProxy":
        proxy_ref = self
        self._managed_http = managed_http

        def bind(label, address, handler, *, name=None):
            if managed_http is not None:
                return managed_http.bind(label, _ProxyServer, address, handler, name=name)
            return http_listener(_ProxyServer, address, handler, name=name)

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _do_http(self, method: str) -> None:
                proxy_ref._handle_http(self, method)

            def do_GET(self) -> None:
                self._do_http("GET")

            def do_HEAD(self) -> None:
                self._do_http("HEAD")

            def do_POST(self) -> None:
                self._do_http("POST")

            def do_PUT(self) -> None:
                self._do_http("PUT")

            def do_PATCH(self) -> None:
                self._do_http("PATCH")

            def do_DELETE(self) -> None:
                self._do_http("DELETE")

            def do_OPTIONS(self) -> None:
                self._do_http("OPTIONS")

            def do_CONNECT(self) -> None:
                proxy_ref._handle_connect(self)

            def log_message(self, *_args: object) -> None:
                pass

        # Bind strictly to loopback; if requested port is busy, fall back cleanly to +1 or ephemeral 0
        candidates = [self.requested_port]
        if self.requested_port > 0:
            candidates.extend([self.requested_port + 1, 0])
        last_exc: Exception | None = None
        for p in candidates:
            try:
                self._httpd = bind("egress", (self.listen_host, int(p)), Handler)
                self.addr = (self.listen_host, int(self._httpd.server_address[1]))
                last_exc = None
                break
            except OSError as exc:
                last_exc = exc
        if last_exc is not None or self._httpd is None:
            raise last_exc or RuntimeError("Failed to bind EgressMembraneProxy")

        if peer_scope is not None:
            class ScopedHandler(Handler):
                peer_restricted = True
                timeout = 15.0

                def _permitted(self, method: str) -> bool:
                    if peer_scope.prepare(self, method):
                        return True
                    self.close_connection = True
                    self.send_error(403, "Peer Egress destination or request is not permitted")
                    return False

                def _do_http(self, method: str) -> None:
                    if self._permitted(method):
                        super()._do_http(method)

                def do_CONNECT(self) -> None:
                    if self._permitted("CONNECT"):
                        super().do_CONNECT()

            try:
                self._peer_httpd = bind("peer-egress", ("127.0.0.1", 0), ScopedHandler, name="peer-egress")
                if managed_http is None:
                    threading.Thread(target=self._peer_httpd.serve_forever,
                                     name="chimera-peer-egress", daemon=True).start()
            except BaseException:
                if self._peer_httpd is not None:
                    self._close_http_listener(self._peer_httpd, serving=False)
                    self._peer_httpd = None
                self._close_http_listener(self._httpd, serving=False)
                self._httpd = None
                raise

        if managed_http is None:
            self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
            self._thread.start()
        return self

    def _close_http_listener(self, server, *, serving: bool = True) -> None:
        if self._managed_http is not None:
            self._managed_http.detach(server)
        elif serving:
            server.shutdown()
        server.server_close()

    def close(self) -> None:
        self._closed = True
        self._clear_standby_pool()
        if self._peer_httpd is not None:
            self._close_http_listener(self._peer_httpd)
            self._peer_httpd = None
        if self._httpd is not None:
            try:
                self._close_http_listener(self._httpd)
            except Exception:
                pass
            self._httpd = None

    def _clear_standby_pool(self) -> None:
        with self._standby_lock:
            items = list(self._standby_pool.values())
            self._standby_pool.clear()
            self._standby_warming.clear()
        for sock, _ip, _exp in items:
            try:
                sock.close()
            except OSError:
                pass

    def _pop_standby(self, host: str, port: int, *, required_ip: str | None = None) -> tuple[socket.socket, str] | None:
        if not self.enable_standby_pool:
            return None
        key = (host.lower(), int(port))
        now = time.monotonic()
        stale: list[socket.socket] = []
        picked: tuple[socket.socket, str] | None = None
        with self._standby_lock:
            for k in list(self._standby_pool.keys()):
                s, _ip, exp = self._standby_pool[k]
                if now >= exp:
                    self._standby_pool.pop(k, None)
                    stale.append(s)
            entry = self._standby_pool.get(key)
            if entry is not None:
                s, ip, _exp = entry
                if required_ip and ip != required_ip:
                    # Preserve standby socket for unpinned/matching callers instead of breaking sticky affinity
                    entry = None
                else:
                    self._standby_pool.pop(key, None)
            if entry is not None:
                s, ip, _exp = entry
                if _socket_still_alive(s):
                    picked = (s, ip)
                else:
                    stale.append(s)
        for s in stale:
            try:
                s.close()
            except OSError:
                pass
        return picked

    def _note_host_heat_and_prewarm(self, host: str, port: int, preferred_ip: str) -> None:
        if not self.enable_standby_pool or self._closed or not preferred_ip:
            return
        key = (host.lower(), int(port))
        now = time.monotonic()
        should_warm = False
        with self._standby_lock:
            dq = self._hot_hosts.setdefault(key, collections.deque(maxlen=8))
            dq.append(now)
            while dq and (now - dq[0]) > 30.0:
                dq.popleft()
            if len(dq) >= 2 and key not in self._standby_pool and key not in self._standby_warming:
                self._standby_warming.add(key)
                should_warm = True
        if not should_warm:
            return

        def _warm() -> None:
            sock: socket.socket | None = None
            try:
                if self._closed:
                    return
                t0 = time.perf_counter()
                sock = socket.create_connection((preferred_ip, int(port)), timeout=min(1.5, self.connect_attempt_timeout_s))
                _tune_tcp_socket(sock)
                ms = (time.perf_counter() - t0) * 1000.0
                self._pop_bandit.record(host, preferred_ip, True, ms)
                evicted: socket.socket | None = None
                with self._standby_lock:
                    if self._closed or key in self._standby_pool:
                        evicted = sock
                        sock = None
                    else:
                        self._standby_pool[key] = (sock, preferred_ip, time.monotonic() + self.standby_ttl_s)
                        self._standby_pool.move_to_end(key)
                        sock = None
                        while len(self._standby_pool) > self.max_standby_sockets:
                            _, (old_s, _old_ip, _old_exp) = self._standby_pool.popitem(last=False)
                            evicted = old_s
                if evicted is not None:
                    try:
                        evicted.close()
                    except OSError:
                        pass
            except OSError:
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            finally:
                with self._standby_lock:
                    self._standby_warming.discard(key)

        threading.Thread(target=_warm, name=f"chimera-prewarm-{port}", daemon=True).start()

    def _dial_via_peer_proxy(
        self,
        host: str,
        port: int,
        timeout_s: float = 5.0,
        *,
        sticky_key: str = "",
    ) -> tuple[socket.socket, str] | None:
        if self.peer_proxy_resolver is None or _is_local_host(host):
            return None
        try:
            peer_url = self.peer_proxy_resolver()
        except Exception:
            return None
        if not peer_url:
            return None
        parsed = urllib.parse.urlsplit(str(peer_url))
        phost = parsed.hostname or ""
        pport = int(parsed.port or 9781)
        if not phost:
            return None
        plabel = f"peer:{phost}:{pport}"
        if self._pop_bandit.is_circuit_open(host, plabel):
            return None
        sock: socket.socket | None = None
        t0 = time.perf_counter()
        try:
            sock = socket.create_connection((phost, pport), timeout=timeout_s)
            _tune_tcp_socket(sock)
            sock.settimeout(timeout_s)
            hdr_lines = [
                f"CONNECT {host}:{int(port)} HTTP/1.1",
                f"Host: {host}:{int(port)}",
                "X-Chimera-App: peer-failover",
                "X-Chimera-Peer-Hop: 1",
            ]
            if sticky_key:
                hdr_lines.append(f"X-Chimera-Sticky-Key: {sticky_key[:128]}")
            auth_tok = self.peer_auth_secret
            if auth_tok is None:
                try:
                    from .peer_guard import load_peer_secret

                    auth_tok = load_peer_secret()
                except Exception:
                    auth_tok = ""
            if auth_tok:
                hdr_lines.append(f"X-Chimera-Peer-Auth: {auth_tok}")
            req = ("\r\n".join(hdr_lines) + "\r\n\r\n").encode("ascii", errors="ignore")
            sock.sendall(req)
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise OSError("peer proxy closed during CONNECT")
                buf += chunk
                if len(buf) > 16384:
                    raise OSError("peer proxy CONNECT header overflow")
            first_line = buf.split(b"\r\n", 1)[0]
            if b" 200 " not in first_line:
                raise OSError(f"peer proxy CONNECT rejected: {first_line!r}")
            sock.settimeout(None)
            return sock, plabel
        except Exception:
            ms = (time.perf_counter() - t0) * 1000.0
            self._pop_bandit.record(host, plabel, False, ms, route="peer")
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            return None

    @staticmethod
    def _is_global_ip(ip_str: str) -> bool:
        try:
            return bool(ipaddress.ip_address(str(ip_str)).is_global)
        except ValueError:
            return False

    def _hedged_connect(
        self,
        host: str,
        port: int,
        *,
        timeout_s: float = 10.0,
        allow_standby: bool = True,
        allow_peer_failover: bool = True,
        sticky_key: str = "",
        sticky_mode: str = "soft",
        hemisphere_mode: str = "failover",
        require_public_ip: bool = False,
        public_unicast_only: bool = False,
    ) -> tuple[socket.socket, str, str, float]:
        sock, ip, route, ms, _pin = self._hedged_connect_ex(
            host,
            port,
            timeout_s=timeout_s,
            allow_standby=allow_standby,
            allow_peer_failover=allow_peer_failover,
            sticky_key=sticky_key,
            sticky_mode=sticky_mode,
            hemisphere_mode=hemisphere_mode,
            require_public_ip=require_public_ip,
            public_unicast_only=public_unicast_only,
        )
        return sock, ip, route, ms

    def _hedged_connect_ex(
        self,
        host: str,
        port: int,
        *,
        timeout_s: float = 10.0,
        allow_standby: bool = True,
        allow_peer_failover: bool = True,
        sticky_key: str = "",
        sticky_mode: str = "soft",
        hemisphere_mode: str = "failover",
        require_public_ip: bool = False,
        public_unicast_only: bool = False,
    ) -> tuple[socket.socket, str, str, float, str]:
        """Connect using Sticky Pin + Standby Pool -> Multi-PoP UCB1 Hedged Race -> Dual-Hemisphere Peer Failover.

        Returns (socket, winner_ip_or_peer, route_tag, connect_ms, pin_state).
        """
        t0 = time.perf_counter()
        h = str(host or "").strip()
        p = int(port)
        skey = str(sticky_key or "").strip()
        smode = str(sticky_mode or "soft").strip().lower()
        hmode = str(hemisphere_mode or "failover").strip().lower()
        if is_sovereign_direct_host(h):
            # Never peer-hop or dual-hemisphere race identity/AI domains across hosts (prevents IP/region flapping)
            allow_peer_failover = False
            hmode = "failover"
            with self._stats_lock:
                self._stats["sovereign_direct_pins"] += 1

        if public_unicast_only:
            require_public_ip = True
            allow_standby = allow_peer_failover = False
            skey, hmode = "", "failover"
        raw_ips = self._dns.resolve(h, p)
        if p == self.addr[1] and any(self._is_listener(ip, p) for ip in [h, *raw_ips]):
            raise PermissionError("egress_listener_is_not_an_upstream")
        if require_public_ip:
            predicate = _public_unicast if public_unicast_only else self._is_global_ip
            raw_ips = [ip for ip in raw_ips if predicate(ip)]
            if not raw_ips:
                raise PermissionError(f"peer_hop_private_target_blocked:{h}")

        candidates, pin_state, pinned_ip = self._pop_bandit.rank_with_pin(h, raw_ips, skey)
        candidates = candidates[:4]

        # 1. Zero-RTT pre-warmed standby socket hit (honors sticky pin IP when set!)
        if allow_standby and (not skey or pinned_ip):
            warm = self._pop_standby(h, p, required_ip=(pinned_ip or None))
            if warm is not None:
                sock, ip = warm
                ms = (time.perf_counter() - t0) * 1000.0
                if skey:
                    self._pop_bandit.pin(h, skey, ip)
                self._note_host_heat_and_prewarm(h, p, ip)
                return sock, ip, "standby", ms, (pin_state if skey else "NONE")

        if not candidates:
            if require_public_ip:
                raise PermissionError(f"peer_hop_no_public_ip:{h}")
            sock = socket.create_connection((h, p), timeout=timeout_s)
            _tune_tcp_socket(sock)
            ms = (time.perf_counter() - t0) * 1000.0
            peer_ip = str(sock.getpeername()[0])
            self._pop_bandit.record(h, peer_ip, True, ms)
            if skey:
                self._pop_bandit.pin(h, skey, peer_ip)
            return sock, peer_ip, "direct", ms, ("SET" if skey else "NONE")

        # Single IP fast path (unless dual-hemisphere hedging is enabled)
        if len(candidates) == 1 and hmode != "dual":
            ip = candidates[0]
            try:
                sock = socket.create_connection((ip, p), timeout=min(timeout_s, self.connect_attempt_timeout_s))
                _tune_tcp_socket(sock)
                ms = (time.perf_counter() - t0) * 1000.0
                self._pop_bandit.record(h, ip, True, ms)
                if skey:
                    self._pop_bandit.pin(h, skey, ip)
                if allow_standby and not _is_local_host(h):
                    self._note_host_heat_and_prewarm(h, p, ip)
                return sock, ip, "direct", ms, pin_state
            except OSError:
                ms = (time.perf_counter() - t0) * 1000.0
                self._pop_bandit.record(h, ip, False, ms)
                if allow_peer_failover:
                    peer_res = self._dial_via_peer_proxy(h, p, timeout_s=min(timeout_s, 5.0), sticky_key=skey)
                    if peer_res is not None:
                        psock, plabel = peer_res
                        pms = (time.perf_counter() - t0) * 1000.0
                        self._pop_bandit.record(h, plabel, True, pms, route="peer")
                        return psock, plabel, "peer", pms, ("FAILOVER" if skey else "NONE")
                raise

        # 3. Staggered Happy-Eyeballs / Hedged TCP Race across PoP IPs (+ optional Dual-Hemisphere peer hedge)
        win_lock = threading.Lock()
        winner_ev = threading.Event()
        all_done_ev = threading.Event()
        state: dict[str, Any] = {
            "sock": None,
            "ip": "",
            "idx": -1,
            "is_peer": False,
            "errors": [],
            "started": 0,
            "finished": 0,
            "all_launched": False,
        }
        attempt_timeout = min(timeout_s, self.connect_attempt_timeout_s)

        def _try_ip(idx: int, ip: str) -> None:
            ts = time.perf_counter()
            s: socket.socket | None = None
            try:
                s = socket.create_connection((ip, p), timeout=attempt_timeout)
                _tune_tcp_socket(s)
                dur_ms = (time.perf_counter() - ts) * 1000.0
                self._pop_bandit.record(h, ip, True, dur_ms)
                claimed = False
                with win_lock:
                    if state["sock"] is None:
                        state["sock"] = s
                        state["ip"] = ip
                        state["idx"] = idx
                        state["is_peer"] = False
                        claimed = True
                        winner_ev.set()
                    state["finished"] += 1
                    if state["all_launched"] and state["finished"] >= state["started"]:
                        all_done_ev.set()
                if not claimed and s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass
            except Exception as exc:
                dur_ms = (time.perf_counter() - ts) * 1000.0
                self._pop_bandit.record(h, ip, False, dur_ms)
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass
                with win_lock:
                    state["errors"].append(f"{ip}:{exc}")
                    state["finished"] += 1
                    if state["all_launched"] and state["finished"] >= state["started"]:
                        all_done_ev.set()

        def _try_peer() -> None:
            ts = time.perf_counter()
            peer_res = self._dial_via_peer_proxy(h, p, timeout_s=min(timeout_s, 5.0), sticky_key=skey)
            if peer_res is not None:
                psock, plabel = peer_res
                dur_ms = (time.perf_counter() - ts) * 1000.0
                self._pop_bandit.record(h, plabel, True, dur_ms, route="peer")
                claimed = False
                with win_lock:
                    if state["sock"] is None:
                        state["sock"] = psock
                        state["ip"] = plabel
                        state["idx"] = 99
                        state["is_peer"] = True
                        claimed = True
                        winner_ev.set()
                    state["finished"] += 1
                    if state["all_launched"] and state["finished"] >= state["started"]:
                        all_done_ev.set()
                if not claimed:
                    try:
                        psock.close()
                    except OSError:
                        pass
            else:
                with win_lock:
                    state["errors"].append("peer:failed")
                    state["finished"] += 1
                    if state["all_launched"] and state["finished"] >= state["started"]:
                        all_done_ev.set()

        def _launch(idx: int, ip: str) -> None:
            with win_lock:
                state["started"] += 1
            threading.Thread(target=_try_ip, args=(idx, ip), name=f"chimera-race-{idx}", daemon=True).start()

        # Primary grace delay: sticky-pinned PoP gets slightly longer grace (250ms) to avoid KV-cache churn
        primary_delay = max(self.hedge_delay_s, 0.25) if (pin_state == "HIT" and smode == "soft") else self.hedge_delay_s
        if pin_state == "HIT" and smode == "strict":
            primary_delay = min(attempt_timeout, 1.5)

        _launch(0, candidates[0])
        if len(candidates) > 1 and not winner_ev.wait(timeout=primary_delay):
            _launch(1, candidates[1])
            if len(candidates) > 2 and not winner_ev.wait(timeout=self.hedge_delay_s):
                for idx in range(2, len(candidates)):
                    _launch(idx, candidates[idx])

        # Opt-in Dual-Hemisphere adaptive peer hedge (win-desktop <-> svhome concurrent race)
        if hmode == "dual" and allow_peer_failover and self.peer_proxy_resolver is not None and not winner_ev.is_set():
            rem_peer_wait = max(0.0, self.peer_hedge_delay_s - (time.perf_counter() - t0))
            if rem_peer_wait == 0.0 or not winner_ev.wait(timeout=rem_peer_wait):
                with win_lock:
                    state["started"] += 1
                threading.Thread(target=_try_peer, name="chimera-peer-hedge", daemon=True).start()

        with win_lock:
            state["all_launched"] = True
            if state["finished"] >= state["started"]:
                all_done_ev.set()

        deadline = t0 + min(timeout_s, attempt_timeout + 0.5)
        while not winner_ev.is_set() and not all_done_ev.is_set():
            rem = deadline - time.perf_counter()
            if rem <= 0:
                break
            winner_ev.wait(timeout=min(rem, 0.05))

        with win_lock:
            win_sock = state["sock"]
            win_ip = str(state["ip"])
            win_idx = int(state["idx"])
            win_is_peer = bool(state["is_peer"])
            errs = list(state["errors"])

        if win_sock is not None:
            ms = (time.perf_counter() - t0) * 1000.0
            if win_is_peer:
                return win_sock, win_ip, "peer-hedge", ms, ("FAILOVER" if skey else "NONE")
            route_tag = "hedged" if win_idx > 0 else "direct"
            final_pin = pin_state
            if skey:
                if pin_state == "HIT" and win_ip != pinned_ip:
                    final_pin = "FAILOVER"
                self._pop_bandit.pin(h, skey, win_ip)
            if allow_standby and not _is_local_host(h):
                self._note_host_heat_and_prewarm(h, p, win_ip)
            return win_sock, win_ip, route_tag, ms, final_pin

        # 4. Last-resort Peer-Egress Failover (e.g. svhome:9781 over PHANTOM-5MS)
        if allow_peer_failover and hmode != "dual":
            peer_res = self._dial_via_peer_proxy(h, p, timeout_s=min(timeout_s, 5.0), sticky_key=skey)
            if peer_res is not None:
                psock, plabel = peer_res
                pms = (time.perf_counter() - t0) * 1000.0
                self._pop_bandit.record(h, plabel, True, pms, route="peer")
                return psock, plabel, "peer", pms, ("FAILOVER" if skey else "NONE")

        raise OSError(f"all PoP candidates failed for {h}:{p}: {'; '.join(errs[:4])}")

    @property
    def url(self) -> str:
        return f"http://{self.addr[0]}:{self.addr[1]}"

    def _bump(self, app: str, **deltas: Any) -> None:
        with self._stats_lock:
            for k, v in deltas.items():
                self._stats[k] = self._stats.get(k, 0) + v
            if app:
                pa = self._stats["per_app"].setdefault(app, {"requests": 0, "hits": 0, "bytes_saved": 0})
                pa["requests"] += int(deltas.get("requests_total", 0))
                pa["hits"] += int(deltas.get("cache_hits", 0)) + int(deltas.get("coalesced_hits", 0))
                pa["bytes_saved"] += int(deltas.get("bytes_saved", 0))

    def _cache_key(self, method: str, url: str) -> str:
        return f"{method.upper()}:{url}"

    def _cache_get(self, key: str) -> tuple[dict[str, Any] | None, bool]:
        now = time.monotonic()
        with self._cache_lock:
            entry = self._cache.get(key)
            if entry is None:
                return None, False
            self._cache.move_to_end(key)
            fresh = now < float(entry["expires_at"])
            return dict(entry), fresh

    def _cache_put(self, key: str, status: int, headers: list[tuple[str, str]], body: bytes, ttl_s: float) -> None:
        if len(body) > max(1024 * 1024, self.max_cache_bytes // 4):
            return
        etag = ""
        for hk, hv in headers:
            if hk.lower() == "etag":
                etag = hv
                break
        item = {
            "status": int(status),
            "headers": list(headers),
            "body": body,
            "etag": etag,
            "size": len(body),
            "expires_at": time.monotonic() + max(0.05, ttl_s),
        }
        with self._cache_lock:
            old = self._cache.pop(key, None)
            if old is not None:
                self._cache_bytes -= int(old["size"])
            self._cache[key] = item
            self._cache_bytes += item["size"]
            while (
                len(self._cache) > self.max_cache_entries
                or self._cache_bytes > self.max_cache_bytes
            ) and self._cache:
                _, evicted = self._cache.popitem(last=False)
                self._cache_bytes -= int(evicted["size"])

    def _parse_ttl(self, headers: list[tuple[str, str]], override_hdr: str | None) -> float:
        for name, value in headers:
            low = value.lower()
            if (name.lower() == "set-cookie"
                    or name.lower() == "vary" and "*" in low
                    or name.lower() == "cache-control" and any(k in low for k in ("private", "no-cache", "no-store"))):
                return 0.0
        if override_hdr:
            try:
                return max(0.0, min(3600.0, float(override_hdr)))
            except ValueError:
                pass
        for hk, hv in headers:
            if hk.lower() == "cache-control":
                low = hv.lower()
                if "no-store" in low:
                    return 0.0
                for part in low.split(","):
                    part = part.strip()
                    if part.startswith("max-age="):
                        try:
                            return max(0.0, min(3600.0, float(part.split("=", 1)[1])))
                        except ValueError:
                            pass
        return self.default_ttl_s

    @staticmethod
    def _cassette_name(method: str, url: str) -> str:
        ts = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S_%f")
        digest = hashlib.blake2s(f"{method}:{url}:{ts}".encode("utf-8"), digest_size=4).hexdigest()
        return f"cassette_{ts}_{digest}.json"

    def _record_cassette(
        self,
        app: str,
        method: str,
        url: str,
        req_headers: dict[str, str],
        status: int,
        resp_headers: list[tuple[str, str]],
        body: bytes,
        error: str = "",
        *,
        name: str | None = None,
        body_size: int | None = None,
    ) -> str | None:
        if self.cassettes_dir is None:
            return None
        name = name or self._cassette_name(method, url)
        path = self.cassettes_dir / name
        safe_req_hdrs = {
            k: ("***" if k.lower() in ("authorization", "cookie", "x-api-key", "x-chimera-token") else v)
            for k, v in req_headers.items()
        }
        rec = {
            "id": name,
            "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            "app": app,
            "method": method,
            "url": url,
            "request_headers": safe_req_hdrs,
            "status": status,
            "response_headers": resp_headers,
            "body_preview": body[:4096].decode("utf-8", errors="replace"),
            "body_size": len(body) if body_size is None else body_size,
            "error": error,
        }
        try:
            path.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8")
            # Keep newest 50 cassettes only
            files = sorted(self.cassettes_dir.glob("cassette_*.json"))
            for old in files[:-50]:
                try:
                    old.unlink()
                except OSError:
                    pass
            self._bump(app, cassettes_recorded=1)
            return name
        except OSError:
            return None

    def list_cassettes(self, limit: int = 20) -> list[dict[str, Any]]:
        if self.cassettes_dir is None or not self.cassettes_dir.is_dir():
            return []
        files = sorted(self.cassettes_dir.glob("cassette_*.json"), reverse=True)[: max(1, limit)]
        out: list[dict[str, Any]] = []
        for f in files:
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                out.append(
                    {
                        "id": d.get("id", f.name),
                        "ts": d.get("ts"),
                        "app": d.get("app"),
                        "method": d.get("method"),
                        "url": d.get("url"),
                        "status": d.get("status"),
                        "error": d.get("error", ""),
                    }
                )
            except Exception:
                continue
        return out

    def get_cassette(self, cid: str) -> dict[str, Any] | None:
        if self.cassettes_dir is None:
            return None
        safe = Path(cid).name
        p = self.cassettes_dir / safe
        if not p.is_file():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None

    @staticmethod
    def _l7_target(url):
        if (not isinstance(url, str) or not 1 <= len(url) <= 4096 or not url.isascii()
                or any(ord(c) <= 32 or ord(c) == 127 for c in url) or "\\" in url or "#" in url):
            raise ValueError("invalid_cooperative_url")
        parts = urllib.parse.urlsplit(url)
        host = _cooperative_host(parts.hostname)
        if (parts.scheme not in ("http", "https") or not host or parts.username is not None
                or parts.password is not None or parts.port == 0 or parts.path.startswith("//")):
            raise ValueError("invalid_cooperative_url")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        return parts, host, port

    @staticmethod
    def _l7_headers(headers):
        if headers is None:
            return {}, True
        if not isinstance(headers, dict) or len(headers) > 32:
            raise ValueError("invalid_cooperative_headers")
        clean = {}
        share = True
        size = 0
        for name, value in headers.items():
            if not isinstance(name, str) or not isinstance(value, str) or not _L7_HEADER_NAME.fullmatch(name):
                raise ValueError("invalid_cooperative_headers")
            size += len(name) + len(value)
            key = name.lower()
            if size > 8192 or key in clean or any(not 32 <= ord(c) <= 126 for c in value):
                raise ValueError("invalid_cooperative_headers")
            if key in _L7_SENSITIVE or key.startswith("if-"):
                share = False
            if (key in _HOP_BY_HOP or key in {"host", "content-length", "expect", "forwarded", "via"}
                    or key.startswith(("x-chimera-", "x-forwarded-"))):
                continue
            # Unclassified application headers may also carry user credentials.
            if key not in {"accept", "accept-encoding", "accept-language", "cache-control", "user-agent"}:
                share = False
            clean[key] = value
        if {"no-store", "no-cache"}.intersection(_l7_directives(clean.items())):
            share = False
        return clean, share

    def _l7_dial(self, method, parts, host, port, headers, timeout, allow_loopback):
        if allow_loopback and host in ("127.0.0.1", "::1"):
            raw = socket.create_connection((host, port), timeout=timeout)
        else:
            raw, _, _, _ = self._hedged_connect(host, port, timeout_s=timeout, allow_standby=False,
                                                allow_peer_failover=False, public_unicast_only=True)
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            connected_ip = raw.getpeername()[0]
            if not _public_unicast(connected_ip) and not (allow_loopback and connected_ip == host
                                                           and host in ("127.0.0.1", "::1")):
                raise PermissionError("nonpublic_target")
            raw.settimeout(timeout)
            conn.sock = raw
            if parts.scheme == "https":
                conn.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
            target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
            conn.request(method, target, headers={"connection": "close", **headers})
            with conn.getresponse() as response:
                items = response.getheaders()
                if len(items) > 64 or sum(len(k) + len(v) for k, v in items) > 12 * 1024:
                    raise ValueError("cooperative_response_headers_too_large")
                expected = response.length
                if method != "HEAD" and expected is not None and expected > _L7_ITEM_BYTES:
                    # A 429 must still open its circuit even when its body exceeds our budget.
                    if response.status == 429:
                        return response.status, items, b""
                    raise ValueError("cooperative_response_too_large")
                body = response.read(_L7_ITEM_BYTES + 1) if method != "HEAD" else b""
                if len(body) > _L7_ITEM_BYTES:
                    if response.status == 429:
                        return response.status, items, b""
                    raise ValueError("cooperative_response_too_large")
                if method != "HEAD" and expected is not None and expected != len(body):
                    raise ValueError("cooperative_response_incomplete")
                return response.status, items, body
        finally:
            conn.close()
            raw.close()

    def _l7_prune_cooldowns(self, now):
        for host, until in tuple(self._l7_cooldowns.items()):
            if until <= now:
                del self._l7_cooldowns[host]

    def _l7_set_cooldown(self, host, now, ttl):
        until = now + ttl
        if self._l7_cooldowns.get(host, 0) >= until:
            return False
        if host not in self._l7_cooldowns and len(self._l7_cooldowns) >= _L7_MAX_COOLDOWNS:
            # Don't evict a still-active circuit to admit a new one.
            return False
        self._l7_cooldowns[host] = until
        return True

    def export_cooldowns(self):
        with self._l7_lock:
            now = time.monotonic()
            self._l7_prune_cooldowns(now)
            return {host: until - now for host, until in self._l7_cooldowns.items()}

    def import_cooldowns(self, mapping, *, max_hosts=128):
        if not isinstance(mapping, dict) or len(mapping) > _L7_MAX_COOLDOWNS:
            raise ValueError("invalid_cooldown_mapping")
        bound = min(_L7_MAX_COOLDOWNS, max(0, int(max_hosts)))
        imported = 0
        with self._l7_lock:
            now = time.monotonic()
            self._l7_prune_cooldowns(now)
            for i, (name, value) in enumerate(mapping.items()):
                if i >= bound:
                    break
                host = _cooperative_host(name)
                if (not host or _is_local_host(host) or (_is_ip_literal(host) and not _public_unicast(host))
                        or type(value) not in (int, float) or not -10**12 <= value <= 10**12):
                    continue
                imported += self._l7_set_cooldown(host, now, min(600.0, max(5.0, value)))
        return imported

    def _l7_count(self, key):
        with self._l7_lock:
            self._l7_stats[key] += 1

    @staticmethod
    def _l7_error(status, error, headers=()):
        return {"ok": False, "status": status, "error": error, "headers": headers, "body": b""}

    def _l7_ttl(self, headers):
        names = {name for name, _ in headers}
        directives = _l7_directives(headers)
        if (names.intersection({"set-cookie", "set-cookie2", "www-authenticate"})
                or directives.keys() & {"no-store", "private"}
                or any(name == "vary" and "*" in value for name, value in headers)):
            return None
        if "no-cache" in directives:
            return 0.0
        default = min(60.0, max(0.0, self.default_ttl_s))
        age = next((value for name, value in headers if name == "age"), "0")
        try:
            return max(0.0, min(60.0, float(directives.get("s-maxage", directives.get("max-age", default))))
                       - max(0.0, float(age)))
        except (ValueError, OverflowError):
            return 0.0

    def _l7_fetch_once(self, method, parts, host, port, headers, timeout, prior, transport, loopback):
        if not self._l7_capacity.acquire(blocking=False):
            return self._l7_error(503, "cooperative_busy"), None
        try:
            outgoing = dict(headers)
            if prior and prior["etag"]:
                outgoing["if-none-match"] = prior["etag"]
            if transport is not None:
                status, items, body = transport(method, parts.geturl(), outgoing, timeout)
            else:
                status, items, body = self._l7_dial(method, parts, host, port, outgoing, timeout, loopback)
            response_headers = tuple((k.lower(), v) for k, v in items if k.lower() not in _HOP_BY_HOP)
            if status == 429:
                delay = _l7_retry_after(next((v for k, v in response_headers if k == "retry-after"), None))
                with self._l7_lock:
                    now = time.monotonic()
                    self._l7_prune_cooldowns(now)
                    self._l7_set_cooldown(host, now, delay)
            if len(body) > _L7_ITEM_BYTES:
                return self._l7_error(502, "cooperative_response_too_large"), None
            ttl = self._l7_ttl(response_headers)
            if status == 304 and prior and prior["etag"] and ttl is not None:
                # Overlay changed metadata, but never return the body's stale content length from a 304.
                updates = tuple(pair for pair in response_headers if pair[0] != "content-length")
                replaced = {name for name, _ in updates}
                response_headers = tuple(p for p in prior["result"]["headers"] if p[0] not in replaced) + updates
                body, status = prior["result"]["body"], 200
                ttl = self._l7_ttl(response_headers)
                self._l7_count("etag_304")
            result = {"ok": 200 <= status < 400, "status": status, "headers": response_headers, "body": body}
            cache_info = (next((v for k, v in response_headers if k == "etag"), ""), ttl) if status == 200 and ttl is not None else None
            return result, cache_info
        except PermissionError:
            self._l7_count("blocked_targets")
            return self._l7_error(403, "nonpublic_target"), None
        except (OSError, http.client.HTTPException, ValueError):
            self._l7_count("errors")
            return self._l7_error(502, "cooperative_upstream_failed"), None
        finally:
            self._l7_capacity.release()

    def cooperative_fetch(self, url, *, method="GET", headers=None, timeout_s=10.0, allowlist=None,
                          require_allowlist=False, app="cooperative", _transport=None, _allow_loopback_for_test=False):
        """Bounded explicit HTTP exchange; redirects are returned, never followed.

        Hosting adapters must require an operator allowlist and must not expose
        either test injection parameter. Raw URL and response data are not telemetry.
        """
        self._l7_count("requests")
        try:
            parts, host, port = self._l7_target(url)
            clean, share = self._l7_headers(headers)
            if method not in ("GET", "HEAD") or type(timeout_s) not in (int, float) or not 0.1 <= timeout_s <= 15:
                raise ValueError("invalid_cooperative_request")
            if isinstance(allowlist, str):
                allowlist = allowlist.split(",")
            allowed = {_cooperative_host(value.strip()) for value in (allowlist or ()) if isinstance(value, str)}
        except (ValueError, TypeError):
            return self._l7_error(400, "invalid_cooperative_request")
        if (require_allowlist or allowlist is not None) and host not in allowed:
            self._l7_count("blocked_targets")
            return self._l7_error(403, "host_not_allowlisted")
        if (_is_local_host(host) or (_is_ip_literal(host) and not _public_unicast(host))) and not (
                _allow_loopback_for_test and host in ("127.0.0.1", "::1")):
            self._l7_count("blocked_targets")
            return self._l7_error(403, "nonpublic_target")
        if (self.dlp_enabled and host not in self.dlp_allow_hosts
                and (_DLP_SECRET_RE.search(url) or _DLP_SECRET_RE.search(urllib.parse.unquote(url)))):
            self._l7_count("dlp_blocked")
            return self._l7_error(403, "chimera_dlp_secret_leak_blocked")
        with self._stats_lock:
            existing_until = self._domain_429_cooldown_until.get(host, 0)
        # Isolate test-injected and real upstream cache/flight identities.
        route = (id(_transport), bool(_allow_loopback_for_test)) if _transport or _allow_loopback_for_test else None
        key = hashlib.sha256(json.dumps([method, url, sorted(clean.items()), route]).encode()).digest() if share else None
        with self._l7_lock:
            now = time.monotonic()
            until = max(existing_until, self._l7_cooldowns.get(host, 0))
            if until > now:
                self._l7_stats["cooldown_short_circuits"] += 1
                return self._l7_error(429, "cooperative_cooldown", (("retry-after", str(math.ceil(until - now))),))
            prior = self._l7_cache.get(key)
            if prior and now < prior["fresh_until"]:
                self._l7_stats["hits"] += 1
                self._l7_cache.move_to_end(key)
                return dict(prior["result"])
            flight = self._l7_inflight.get(key)
            leader = key is not None and flight is None
            if leader:
                if len(self._l7_inflight) >= 32:
                    return self._l7_error(503, "cooperative_busy")
                flight = {"ready": threading.Event(), "public": None}
                self._l7_inflight[key] = flight
        if flight is not None and not leader:
            if not flight["ready"].wait(timeout_s):
                return self._l7_error(504, "cooperative_flight_timeout")
            if flight["public"] is not None:
                self._l7_count("coalesced")
                return dict(flight["public"])
            # A private/cache-prohibited response is not shared, even for identical requests.
            with self._l7_lock:
                until = self._l7_cooldowns.get(host, 0) - time.monotonic()
                if until > 0:
                    self._l7_stats["cooldown_short_circuits"] += 1
                    return self._l7_error(429, "cooperative_cooldown", (("retry-after", str(math.ceil(until))),))
            prior = None
        try:
            result, cache_info = self._l7_fetch_once(method, parts, host, port, clean, timeout_s, prior,
                                                     _transport, _allow_loopback_for_test)
            if leader:
                with self._l7_lock:
                    # Don't leave stale data eligible after a definitive private/error response.
                    removed = self._l7_cache.pop(key, None)
                    if removed:
                        self._l7_bytes -= removed["weight"]
                    if cache_info is not None:
                        etag, ttl = cache_info
                        weight = len(result["body"]) + sum(len(k) + len(v) + 8 for k, v in result["headers"]) + 256
                        if weight <= _L7_ITEM_BYTES and (ttl > 0 or etag):
                            self._l7_cache[key] = {"result": dict(result), "etag": etag, "weight": weight,
                                                   "fresh_until": time.monotonic() + ttl}
                            self._l7_bytes += weight
                            while len(self._l7_cache) > _L7_CACHE_ENTRIES or self._l7_bytes > _L7_CACHE_BYTES:
                                self._l7_bytes -= self._l7_cache.popitem(last=False)[1]["weight"]
                        flight["public"] = dict(result)
            return result
        finally:
            if leader:
                with self._l7_lock:
                    self._l7_inflight.pop(key, None)
                    flight["ready"].set()

    def _upstream_fetch(
        self,
        method: str,
        url: str,
        req_headers: dict[str, str],
        req_body: bytes,
        allow_retry: bool,
        timeout_s: float = 15.0,
        *,
        cache_candidate: bool = True,
        ttl_override: str | None = None,
    ) -> tuple[int, list[tuple[str, str]], bytes | StreamingResponse, int]:
        parsed = urllib.parse.urlsplit(url)
        scheme = parsed.scheme.lower() or "http"
        host = parsed.hostname or ""
        host_low = host.strip().lower()
        is_sov_host = is_sovereign_direct_host(host_low)
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        # Fast-fail active 429 cooldown circuit so child loops cannot hammer rate-limited upstreams
        now_m_pre = time.monotonic()
        with self._stats_lock:
            cd_until = self._domain_429_cooldown_until.get(host_low, 0.0)
            if cd_until > 0.0 and now_m_pre >= cd_until:
                self._domain_429_cooldown_until.pop(host_low, None)
                cd_until = 0.0
            if cd_until > now_m_pre:
                self._stats["circuit_429_short_circuits"] += 1
                rem_s = max(1, int(math.ceil(cd_until - now_m_pre)))
                return (
                    429,
                    [
                        ("Content-Type", "application/json"),
                        ("Retry-After", str(rem_s)),
                        ("X-Chimera-429-Circuit", "OPEN"),
                    ],
                    json.dumps({"error": "chimera_429_circuit_open", "retry_after_s": rem_s}).encode("utf-8"),
                    0,
                )

        clean_headers = {
            k: v
            for k, v in req_headers.items()
            if k.lower() not in _HOP_BY_HOP and not k.lower().startswith("x-chimera-")
        }
        clean_headers["Host"] = parsed.netloc
        clean_headers.setdefault("Accept-Encoding", "identity")

        attempts = (self.max_retries + 1) if allow_retry else 1
        retries_used = 0
        last_status = 502
        last_headers: list[tuple[str, str]] = []
        last_body = b""

        sticky_key = str(
            req_headers.get("X-Chimera-Sticky-Key")
            or req_headers.get("X-Chimera-Prefix-Sticky")
            or req_headers.get("x-chimera-sticky-key")
            or req_headers.get("x-chimera-prefix-sticky")
            or ""
        ).strip()
        is_peer_hop = str(req_headers.get("X-Chimera-Peer-Hop") or req_headers.get("x-chimera-peer-hop") or "").strip() == "1"
        hemisphere_mode = str(req_headers.get("X-Chimera-Hemisphere") or req_headers.get("x-chimera-hemisphere") or "failover").strip().lower()
        proxy_ref = self

        class _HedgedHTTPConnection(http.client.HTTPConnection):
            def connect(self) -> None:
                sock, _ip, _route, _ms = proxy_ref._hedged_connect(
                    self.host,
                    self.port,
                    timeout_s=float(self.timeout or 10.0),
                    allow_standby=False,
                    allow_peer_failover=not is_peer_hop,
                    sticky_key=sticky_key,
                    hemisphere_mode=hemisphere_mode,
                )
                sock.settimeout(self.timeout)
                self.sock = sock

        class _HedgedHTTPSConnection(http.client.HTTPSConnection):
            def connect(self) -> None:
                raw_sock, _ip, _route, _ms = proxy_ref._hedged_connect(
                    self.host,
                    self.port,
                    timeout_s=float(self.timeout or 10.0),
                    allow_standby=False,
                    allow_peer_failover=not is_peer_hop,
                    sticky_key=sticky_key,
                    hemisphere_mode=hemisphere_mode,
                )
                raw_sock.settimeout(self.timeout)
                self.sock = self._context.wrap_socket(raw_sock, server_hostname=self.host)

        for idx in range(attempts):
            conn: http.client.HTTPConnection | None = None
            try:
                if scheme == "https":
                    ctx = ssl.create_default_context()
                    conn = _HedgedHTTPSConnection(host, port, timeout=timeout_s, context=ctx)
                else:
                    conn = _HedgedHTTPConnection(host, port, timeout=timeout_s)
                conn.request(method, path, body=req_body if req_body else None, headers=clean_headers)
                resp = conn.getresponse()
                hdrs = [(k, v) for k, v in resp.getheaders() if k.lower() not in _HOP_BY_HOP]
                shareable = cache_candidate and 200 <= resp.status < 300 and self._parse_ttl(hdrs, ttl_override) > 0
                limit = min(self.max_cache_bytes, max(1024 * 1024, self.max_cache_bytes // 4))
                body = read_response(resp, conn, max(0, limit), shareable)
                if isinstance(body, StreamingResponse):
                    conn = None  # The downstream sender will close the upstream connection.
                last_status, last_headers, last_body = resp.status, hdrs, body
                if resp.status == 429:
                    ra = resp.getheader("Retry-After")
                    parsed_ra: float | None = None
                    if ra:
                        try:
                            parsed_ra = float(ra)
                        except ValueError:
                            try:
                                parsed_ra = parsedate_to_datetime(ra).timestamp() - time.time()
                            except (ValueError, TypeError, OverflowError):
                                parsed_ra = None
                    with self._stats_lock:
                        self._stats["http_429_observed"] += 1
                    try:
                        from ..omega_spine.quota_shield import get_quota_shield
                        get_quota_shield().record_http_429(host_low, retry_after_s=float(parsed_ra or 0.0))
                    except Exception:
                        pass

                    # Zero-429 Blind-Retry Law:
                    # 1) Never retry 429 on sovereign identity/AI hosts (open cooldown circuit instead).
                    # 2) Never blind-retry 429 when upstream omitted Retry-After.
                    # 3) If Retry-After > 1.5s, open cooldown circuit and return 429 immediately.
                    if is_sov_host or parsed_ra is None or not math.isfinite(parsed_ra) or parsed_ra > 1.5:
                        with self._stats_lock:
                            if allow_retry and idx < attempts - 1:
                                self._stats["blind_429_retries_suppressed"] += 1
                            if is_sov_host:
                                cd_dur = max(1.0, min(120.0, float(parsed_ra) if (parsed_ra and parsed_ra > 0) else self.sovereign_429_cooldown_s))
                                self._domain_429_cooldown_until[host_low] = time.monotonic() + cd_dur
                            elif parsed_ra is not None and math.isfinite(parsed_ra) and parsed_ra > 1.5 and not _is_local_host(host_low):
                                self._domain_429_cooldown_until[host_low] = time.monotonic() + min(120.0, parsed_ra)
                        return resp.status, hdrs, body, retries_used

                    if allow_retry and idx < attempts - 1:
                        if isinstance(body, StreamingResponse):
                            body.close()
                        retries_used += 1
                        time.sleep(max(0.02, parsed_ra))
                        continue
                    return resp.status, hdrs, body, retries_used

                if resp.status in (502, 503, 504) and allow_retry and idx < attempts - 1:
                    ra = resp.getheader("Retry-After")
                    delay = 0.08 * (idx + 1)
                    if ra:
                        try:
                            delay = float(ra)
                        except ValueError:
                            try:
                                delay = parsedate_to_datetime(ra).timestamp() - time.time()
                            except (ValueError, TypeError, OverflowError):
                                return resp.status, hdrs, body, retries_used
                        if not math.isfinite(delay) or delay > 1.5:
                            return resp.status, hdrs, body, retries_used
                        delay = max(0.02, delay)
                    if isinstance(body, StreamingResponse):
                        body.close()
                    retries_used += 1
                    time.sleep(delay)
                    continue
                return resp.status, hdrs, body, retries_used
            except Exception as exc:
                last_status = 502
                last_headers = [("Content-Type", "application/json")]
                last_body = json.dumps({"error": f"upstream_failed: {exc}"}).encode("utf-8")
                if allow_retry and idx < attempts - 1:
                    retries_used += 1
                    time.sleep(0.06 * (idx + 1))
                    continue
                return last_status, last_headers, last_body, retries_used
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        return last_status, last_headers, last_body, retries_used

    def _send_reply(
        self,
        handler: http.server.BaseHTTPRequestHandler,
        status: int,
        headers: list[tuple[str, str]],
        body: bytes | StreamingResponse,
        membrane_tag: str,
        elapsed_ms: float,
        retries: int = 0,
        cassette_id: str | None = None,
    ) -> int | None:
        stream = body if isinstance(body, StreamingResponse) else None
        sent: int | None = None
        try:
            handler.close_connection = True
            handler.send_response(status)
            content_length = None
            for key, value in headers:
                if key.lower() == "content-length":
                    if value.isascii() and value.isdigit():
                        content_length = value
                elif key.lower() not in _HOP_BY_HOP:
                    handler.send_header(key, value)

            has_body = handler.command != "HEAD" and status >= 200 and status not in (204, 304)
            chunked = False
            if has_body:
                length = stream.length if stream is not None else len(body)
                if length is not None:
                    handler.send_header("Content-Length", str(length))
                elif handler.request_version == "HTTP/1.1":
                    handler.send_header("Transfer-Encoding", "chunked")
                    chunked = True
            elif content_length is not None and (handler.command == "HEAD" or status == 304) and status != 204:
                handler.send_header("Content-Length", content_length)

            handler.send_header("X-Chimera-Membrane", membrane_tag)
            handler.send_header("X-Chimera-Elapsed-Ms", f"{elapsed_ms:.2f}")
            if retries > 0:
                handler.send_header("X-Chimera-Retries", str(retries))
            if cassette_id:
                handler.send_header("X-Chimera-Cassette", cassette_id)
            handler.send_header("Connection", "close")
            handler.end_headers()
            if not has_body:
                sent = 0
            elif stream is not None:
                sent = stream.write_to(handler.wfile, chunked=chunked, capture=bool(cassette_id))
            else:
                handler.wfile.write(body)
                sent = len(body)
        except (OSError, http.client.HTTPException):
            # Once headers have gone downstream, a short transfer must end the connection.
            handler.close_connection = True
        finally:
            if stream is not None:
                stream.close()
        if (self.on_activity is not None and
                membrane_tag.partition("+")[0] in {"MISS", "REVALIDATED", "BYPASS"}):
            try:
                self.on_activity("egress.forward", sent is not None and 200 <= status < 300, status)
            except Exception:
                pass
        return sent

    def _is_listener(self, host: str, port: int) -> bool:
        bound_host, bound_port = self._httpd.server_address[:2] if self._httpd else self.addr
        if not bound_port or port != bound_port:
            return False
        try:
            bound = ipaddress.ip_address(bound_host)
            name = host.strip("[]").lower().rstrip(".")
            if name == "localhost":
                return bound.is_loopback or bound.is_unspecified
            address = ipaddress.ip_address(name)
            address = getattr(address, "ipv4_mapped", None) or address
            return (address == bound or address.is_unspecified
                    or (bound.is_unspecified and address.is_loopback))
        except ValueError:
            return False

    def _handle_http(self, handler: http.server.BaseHTTPRequestHandler, method: str) -> None:
        t0 = time.perf_counter()
        url = handler.path
        if not url.startswith(("http://", "https://")):
            host_hdr = handler.headers.get("Host", "")
            if host_hdr:
                url = f"http://{host_hdr}{url}"
            else:
                self._send_reply(
                    handler,
                    400,
                    [("Content-Type", "application/json")],
                    b'{"error":"absolute_url_required"}',
                    "ERROR",
                    0.0,
                )
                return

        try:
            target = urllib.parse.urlsplit(url)
            port = target.port or (443 if target.scheme == "https" else 80)
        except ValueError:
            handler.close_connection = True
            self._send_reply(handler, 400, [], b"Invalid proxy destination", "ERROR", 0.0)
            return
        via = ", ".join(handler.headers.get_all("Via", []))
        hops = [entry.strip().lower().split() for entry in via.split(",")]
        if self._is_listener(target.hostname or "", port) or any(
            len(hop) >= 2 and hop[1] == self._via_name for hop in hops
        ):
            handler.close_connection = True
            self._send_reply(handler, 508, [], b"Proxy forwarding loop", "LOOP", 0.0)
            return

        app = str(handler.headers.get("X-Chimera-App") or "external")
        bypass = str(handler.headers.get("X-Chimera-Bypass") or "").strip() in ("1", "true", "yes")
        force_record = str(handler.headers.get("X-Chimera-Record") or "").strip() in ("1", "true", "yes")
        ttl_override = handler.headers.get("X-Chimera-TTL")
        clen = int(handler.headers.get("Content-Length", "0") or 0)
        req_body = handler.rfile.read(clen) if clen > 0 else b""
        req_headers = {k: v for k, v in handler.headers.items() if k.lower() != "via"}
        req_headers["Via"] = ", ".join(filter(None, (via, f"1.1 {self._via_name}")))
        sensitive = {"authorization", "proxy-authorization", "cookie", "x-api-key", "x-auth-token",
                     "x-chimera-peer-auth", "x-chimera-token", "range"}
        lowered = {k.lower(): v for k, v in req_headers.items()}
        request_policy = lowered.get("cache-control", "").lower()
        cacheable_method = (method in ("GET", "HEAD") and not bypass and not sensitive.intersection(lowered)
                            and not req_body and not any(p in request_policy for p in ("no-cache", "no-store"))
                            and not any(k.startswith("if-") for k in lowered))
        variants = sorted((k, v) for k, v in lowered.items() if k not in _HOP_BY_HOP and not k.startswith("x-chimera-"))
        variant_key = hashlib.sha256(json.dumps([url, variants], ensure_ascii=True).encode()).hexdigest()
        ckey = self._cache_key(method, variant_key)

        self._bump(app, requests_total=1)

        # 0. Zero-Leak Egress Cryptographic DLP Sentinel (<50 us)
        target_host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if self.dlp_enabled and target_host and target_host not in self.dlp_allow_hosts:
            probe_blob = url + "\n" + req_body[:8192].decode("utf-8", errors="ignore")
            m_dlp = _DLP_SECRET_RE.search(probe_blob)
            if m_dlp:
                self._bump(app, dlp_blocked=1)
                ms = (time.perf_counter() - t0) * 1000.0
                body_blk = json.dumps(
                    {
                        "error": "chimera_dlp_secret_leak_blocked",
                        "host": target_host,
                        "app": app,
                        "pattern_prefix": m_dlp.group(1)[:6] + "***",
                    }
                ).encode("utf-8")
                self._send_reply(
                    handler,
                    403,
                    [("Content-Type", "application/json"), ("X-Chimera-DLP", "BLOCKED")],
                    body_blk,
                    "DLP_BLOCKED",
                    ms,
                )
                return

        if bypass:
            self._bump(app, bypass_count=1)
            st, hdrs, body, _ = self._upstream_fetch(
                method, url, req_headers, req_body, allow_retry=False, cache_candidate=False
            )
            ms = (time.perf_counter() - t0) * 1000.0
            sent = self._send_reply(handler, st, hdrs, body, "BYPASS", ms)
            transferred = body.transferred if isinstance(body, StreamingResponse) else sent or 0
            self._bump(app, bytes_served=transferred, miss_ms_sum=ms, miss_count=1,
                       errors=int(sent is None))
            return

        # 1. Fast Membrane Cache lookup
        cached_entry: dict[str, Any] | None = None
        if cacheable_method:
            cached_entry, is_fresh = self._cache_get(ckey)
            if cached_entry is not None and is_fresh:
                ms = (time.perf_counter() - t0) * 1000.0
                body = cached_entry["body"]
                self._bump(app, cache_hits=1, bytes_saved=len(body), bytes_served=len(body), hit_ms_sum=ms)
                self._send_reply(handler, cached_entry["status"], cached_entry["headers"], body, "HIT", ms)
                return

        # 2. Cross-request Singleflight Coalescing for concurrent idempotent GET/HEAD
        leader = True
        sf_slot: dict[str, Any] | None = None
        if cacheable_method:
            with self._sf_lock:
                existing = self._inflight.get(ckey)
                if existing is not None:
                    leader = False
                    sf_slot = existing
                else:
                    sf_slot = {"event": threading.Event(), "result": None}
                    self._inflight[ckey] = sf_slot

        if not leader and sf_slot is not None:
            sf_slot["event"].wait(timeout=20.0)
            res = sf_slot.get("result")
            if res is not None:
                st, hdrs, body, retries = res
                ms = (time.perf_counter() - t0) * 1000.0
                self._bump(app, coalesced_hits=1, bytes_saved=len(body), bytes_served=len(body), hit_ms_sum=ms)
                self._send_reply(handler, st, hdrs, body, "COALESCED", ms, retries=retries)
                return

        # 3. Leader executes upstream fetch (with ETag conditional GET + 429/502 retry shield)
        streaming: StreamingResponse | None = None
        try:
            fetch_hdrs = dict(req_headers)
            if cached_entry is not None and cached_entry.get("etag"):
                fetch_hdrs["If-None-Match"] = str(cached_entry["etag"])
            st, hdrs, body, retries = self._upstream_fetch(
                method, url, fetch_hdrs, req_body, allow_retry=(method in ("GET", "HEAD", "OPTIONS")),
                cache_candidate=cacheable_method, ttl_override=ttl_override,
            )
            if isinstance(body, StreamingResponse):
                streaming = body
                # An in-progress socket cannot be replayed. Release this flight before the
                # first write so an independent reader never waits behind a slow download.
                if leader and sf_slot is not None:
                    with self._sf_lock:
                        if self._inflight.get(ckey) is sf_slot:
                            self._inflight.pop(ckey)
                    sf_slot["event"].set()
            membrane_tag = "MISS"
            if st == 304 and cached_entry is not None:
                st = cached_entry["status"]
                hdrs = cached_entry["headers"]
                body = cached_entry["body"]
                membrane_tag = "REVALIDATED"
                ttl_s = self._parse_ttl(hdrs, ttl_override)
                if ttl_s > 0:
                    self._cache_put(ckey, st, hdrs, body, ttl_s)
                self._bump(app, etag_revalidated=1, bytes_saved=len(body))
            elif cacheable_method and streaming is None and 200 <= st < 300:
                ttl_s = self._parse_ttl(hdrs, ttl_override)
                if ttl_s > 0:
                    self._cache_put(ckey, st, hdrs, body, ttl_s)

            if retries > 0 and st < 400:
                self._bump(app, retries_rescued=1)
                membrane_tag = f"{membrane_tag}+RESCUED"

            cid: str | None = None
            if st >= 500 or st == 429 or force_record:
                if st >= 500 or st == 429:
                    self._bump(app, errors=1)
                private_reply = any(k.lower() == "set-cookie" or
                                    (k.lower() == "cache-control" and any(x in v.lower() for x in ("private", "no-store")))
                                    for k, v in hdrs)
                if (self.cassettes_dir is not None and not sensitive.intersection(lowered)
                        and not private_reply and "no-store" not in request_policy):
                    if streaming is None:
                        cid = self._record_cassette(app, method, url, req_headers, st, hdrs, body)
                    else:
                        cid = self._cassette_name(method, url)

            if (leader and sf_slot is not None and streaming is None
                    and self._parse_ttl(hdrs, ttl_override) > 0 and 200 <= st < 300):
                sf_slot["result"] = (st, hdrs, body, retries)
            ms = (time.perf_counter() - t0) * 1000.0
            sent = self._send_reply(handler, st, hdrs, body, membrane_tag, ms, retries=retries, cassette_id=cid)
            ms = (time.perf_counter() - t0) * 1000.0
            if streaming is not None and cid:
                self._record_cassette(app, method, url, req_headers, st, hdrs, bytes(streaming.preview),
                                      error="incomplete_transfer" if sent is None else "",
                                      name=cid, body_size=streaming.transferred)
            transferred = streaming.transferred if streaming is not None else sent or 0
            self._bump(app, bytes_served=transferred, miss_ms_sum=ms, miss_count=1,
                       errors=int(sent is None and st < 500 and st != 429))
            self._record_domain_ucb1(target_host, st, ms)
            if self.on_flow is not None:
                try:
                    self.on_flow(
                        "edge",
                        app,
                        urllib.parse.urlsplit(url).hostname or "upstream",
                        f"EGRESS_{membrane_tag}",
                        wire_bytes=transferred,
                        elapsed_ms=ms,
                        detail=f"{method} {st} {url[:60]}",
                        ok=(sent is not None and st < 500),
                    )
                except Exception:
                    pass
        finally:
            if streaming is not None:
                streaming.close()
            if leader and sf_slot is not None:
                sf_slot["event"].set()
                with self._sf_lock:
                    if self._inflight.get(ckey) is sf_slot:
                        self._inflight.pop(ckey, None)

    def _handle_connect(self, handler: http.server.BaseHTTPRequestHandler) -> None:
        t0 = time.perf_counter()
        app = str(handler.headers.get("X-Chimera-App") or "external")
        is_peer_hop = str(handler.headers.get("X-Chimera-Peer-Hop") or "").strip() == "1"
        sticky_key = str(
            handler.headers.get("X-Chimera-Sticky-Key")
            or handler.headers.get("X-Chimera-Prefix-Sticky")
            or ""
        ).strip()
        sticky_mode = str(handler.headers.get("X-Chimera-Sticky-Mode") or "soft").strip().lower()
        hemisphere_mode = str(handler.headers.get("X-Chimera-Hemisphere") or "failover").strip().lower()
        self._bump(app, requests_total=1, connect_tunnels=1)
        peer_restricted = bool(getattr(handler, "peer_restricted", False))
        if peer_restricted:
            authority = urllib.parse.urlsplit("//" + handler.path)
            host, port = authority.hostname, authority.port
        else:
            host, _, port_s = handler.path.partition(":")
            port = int(port_s) if port_s.isdigit() else 443
        upstream: socket.socket | None = None
        peer_slot_acquired = False
        try:
            if is_peer_hop:
                # 1. Peer shared-secret authentication (when configured)
                from .peer_guard import verify_peer_auth

                if not verify_peer_auth(handler.headers.get("X-Chimera-Peer-Auth"), expected=self.peer_auth_secret):
                    self._bump(app, errors=1, peer_fuse_rejects=1)
                    handler.send_response(403, "Peer Auth Failed")
                    handler.send_header("X-Chimera-Peer-Fuse", "AUTH_DENIED")
                    handler.send_header("Content-Length", "0")
                    handler.end_headers()
                    return
                # 2. Lock-free peer_guard hardware/RSS fuse (protects svhome i5-4300U)
                if self.peer_hop_fuse is not None:
                    fuse_ok, fuse_reason = self.peer_hop_fuse()
                    if not fuse_ok:
                        self._bump(app, peer_fuse_rejects=1)
                        handler.send_response(503, "Peer Fuse Open")
                        handler.send_header("X-Chimera-Peer-Fuse", "OPEN")
                        handler.send_header("X-Chimera-Fuse-Reason", str(fuse_reason)[:80])
                        handler.send_header("Content-Length", "0")
                        handler.end_headers()
                        return
                # 3. Concurrent peer-hop tunnel cap (prevents RSS spikes)
                if not self._peer_hop_sem.acquire(blocking=False):
                    self._bump(app, peer_fuse_rejects=1)
                    handler.send_response(503, "Peer Hop Saturated")
                    handler.send_header("X-Chimera-Peer-Fuse", "SATURATED")
                    handler.send_header("Content-Length", "0")
                    handler.end_headers()
                    return
                peer_slot_acquired = True

            upstream, winner_ip, route_tag, connect_ms, pin_state = self._hedged_connect_ex(
                host,
                port,
                timeout_s=10.0,
                allow_standby=not (is_peer_hop or peer_restricted),
                allow_peer_failover=not (is_peer_hop or peer_restricted),
                sticky_key=sticky_key,
                sticky_mode=sticky_mode,
                hemisphere_mode=("failover" if is_peer_hop else hemisphere_mode),
                require_public_ip=(is_peer_hop and not self.allow_private_peer_hop),
            )
            deltas: dict[str, Any] = {}
            if route_tag == "standby":
                deltas["standby_hits"] = 1
            elif route_tag == "hedged":
                deltas["hedged_races"] = 1
                deltas["hedged_rescues"] = 1
                deltas["pop_failovers"] = 1
            elif route_tag == "peer":
                deltas["peer_egress_rescues"] = 1
                deltas["pop_failovers"] = 1
            elif route_tag == "peer-hedge":
                deltas["peer_egress_rescues"] = 1
                deltas["peer_dual_hedges"] = 1
                deltas["pop_failovers"] = 1
            if pin_state == "HIT":
                deltas["sticky_pin_hits"] = 1
            elif pin_state == "SET":
                deltas["sticky_pin_sets"] = 1
            elif pin_state == "FAILOVER":
                deltas["sticky_pin_failovers"] = 1
            if deltas:
                self._bump(app, **deltas)
            self._record_domain_ucb1(host.lower(), 200, connect_ms)
            if self.on_flow is not None:
                try:
                    self.on_flow(
                        "edge",
                        app,
                        host.lower() or "upstream",
                        f"CONNECT_{route_tag.upper()}",
                        wire_bytes=0,
                        elapsed_ms=connect_ms,
                        detail=f"CONNECT {host}:{port} -> {winner_ip} ({connect_ms:.1f}ms)",
                        ok=True,
                    )
                except Exception:
                    pass
            handler.send_response(200, "Connection Established")
            handler.send_header("X-Chimera-Membrane", "TUNNEL")
            handler.send_header("X-Chimera-PoP", winner_ip)
            handler.send_header("X-Chimera-Route", route_tag)
            handler.send_header("X-Chimera-PoP-Pin", pin_state)
            handler.send_header("X-Chimera-Connect-Ms", f"{connect_ms:.2f}")
            handler.end_headers()
            if self.on_activity is not None:
                try:
                    self.on_activity("egress.connect", True, 200)
                except Exception:
                    pass
            client_sock = handler.connection
            _tune_tcp_socket(client_sock)
            _tune_tcp_socket(upstream)
            client_sock.setblocking(False)
            upstream.setblocking(False)
            sockets = [client_sock, upstream]
            total_bytes = 0
            idle_deadline = time.monotonic() + 180.0
            while time.monotonic() < idle_deadline:
                rlist, _, elist = select.select(sockets, [], sockets, 1.0)
                if elist:
                    break
                if not rlist:
                    continue
                idle_deadline = time.monotonic() + 180.0
                for s in rlist:
                    other = upstream if s is client_sock else client_sock
                    try:
                        chunk = s.recv(65536)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        if total_bytes:
                            self._bump(app, bytes_served=total_bytes)
                        return
                    total_bytes += len(chunk)
                    _sendall_nonblocking(other, chunk, timeout_s=15.0)
            if total_bytes:
                self._bump(app, bytes_served=total_bytes)
        except PermissionError as pe:
            self._bump(app, errors=1, peer_fuse_rejects=1)
            try:
                handler.send_response(403, "Peer Hop Target Blocked")
                handler.send_header("X-Chimera-Peer-Fuse", "SSRF_BLOCKED")
                handler.send_header("X-Chimera-Fuse-Reason", str(pe)[:80])
                handler.send_header("Content-Length", "0")
                handler.end_headers()
            except Exception:
                pass
        except Exception:
            ms = (time.perf_counter() - t0) * 1000.0
            self._bump(app, errors=1)
            self._record_domain_ucb1(host.lower(), 502, ms)
            try:
                handler.send_error(502, "CONNECT tunnel failed")
            except Exception:
                pass
        finally:
            if peer_slot_acquired:
                try:
                    self._peer_hop_sem.release()
                except ValueError:
                    pass
            if upstream is not None:
                try:
                    upstream.close()
                except Exception:
                    pass

    def pop_bandit_stats(self) -> list[dict[str, Any]]:
        return self._pop_bandit.snapshot()

    def sticky_pin_stats(self) -> list[dict[str, Any]]:
        return self._pop_bandit.pin_snapshot()

    def record_upstream_purity(
        self,
        account_key: str,
        egress_lane: str,
        verdict: str,
        *,
        host: str = "chatgpt.com",
        quarantine_ttl_s: float = 1800.0,
    ) -> dict[str, Any]:
        """Record 2D (account, egress_lane) upstream purity verdict for non-sovereign hosts."""
        return self._purity_matrix.record(
            account_key,
            egress_lane,
            verdict,
            host=host,
            quarantine_ttl_s=quarantine_ttl_s,
        )

    def select_clean_egress_lane(
        self,
        account_key: str,
        candidate_lanes: list[str] | tuple[str, ...],
        *,
        host: str = "chatgpt.com",
    ) -> dict[str, Any]:
        """Select a clean sticky egress lane while forcing direct ISP for SOVEREIGN_DIRECT_DOMAINS."""
        return self._purity_matrix.select_lane(account_key, candidate_lanes, host=host)

    def purity_matrix_stats(self) -> dict[str, Any]:
        return self._purity_matrix.snapshot()

    def stats(self) -> dict[str, Any]:
        with self._stats_lock:
            st = dict(self._stats)
            st["per_app"] = {k: dict(v) for k, v in self._stats["per_app"].items()}
        with self._cache_lock:
            cache_entries = len(self._cache)
            cache_bytes = self._cache_bytes
        with self._standby_lock:
            standby_pool_size = len(self._standby_pool)
        total = max(1, int(st["requests_total"]))
        hits = int(st["cache_hits"]) + int(st["coalesced_hits"]) + int(st["etag_revalidated"])
        st["url"] = self.url
        st["port"] = self.addr[1]
        st["cache_entries"] = cache_entries
        st["cache_bytes"] = cache_bytes
        st["standby_pool_size"] = standby_pool_size
        st["pops_tracked"] = len(self._pop_bandit.snapshot())
        st["active_sticky_pins"] = len(self._pop_bandit.pin_snapshot())
        st["purity_matrix"] = self._purity_matrix.snapshot()
        st["hit_rate_pct"] = round((hits / total) * 100.0, 2) if st["requests_total"] else 0.0
        st["avg_hit_ms"] = round(st["hit_ms_sum"] / max(1, int(st["cache_hits"]) + int(st["coalesced_hits"])), 3)
        st["avg_miss_ms"] = round(st["miss_ms_sum"] / max(1, int(st["miss_count"])), 2)
        with self._l7_lock:
            st["l7_cooperative"] = {**self._l7_stats, "cache_entries": len(self._l7_cache),
                                    "cache_bytes": self._l7_bytes}
        return st

    def _record_domain_ucb1(self, domain: str, status: int, ms: float) -> None:
        if not domain:
            return
        with self._stats_lock:
            d = self._domains.setdefault(domain, {"requests": 0, "ok": 0, "errors": 0, "rate_limits": 0, "ms_sum": 0.0})
            d["requests"] += 1
            d["ms_sum"] += ms
            if status == 429:
                d["rate_limits"] += 1
            elif status >= 500 or status == 0:
                d["errors"] += 1
            else:
                d["ok"] += 1

    def domain_bandit_stats(self) -> list[dict[str, Any]]:
        with self._stats_lock:
            total_n = max(1, sum(d["requests"] for d in self._domains.values()))
            out: list[dict[str, Any]] = []
            for dom, d in self._domains.items():
                n = max(1, d["requests"])
                avg_ms = d["ms_sum"] / n
                succ_rate = d["ok"] / n
                # UCB1 health score combining success rate, inverse latency, and exploration term
                ucb1 = succ_rate * (100.0 / (100.0 + avg_ms)) + 0.25 * math.sqrt(math.log(total_n + 1.0) / n)
                circuit = "OPEN" if (n >= 3 and (d["errors"] + d["rate_limits"]) / n >= 0.7) else "CLOSED"
                out.append(
                    {
                        "domain": dom,
                        "requests": d["requests"],
                        "ok": d["ok"],
                        "errors": d["errors"],
                        "rate_limits": d["rate_limits"],
                        "avg_ms": round(avg_ms, 2),
                        "ucb1_score": round(ucb1, 4),
                        "circuit": circuit,
                    }
                )
            return sorted(out, key=lambda x: x["ucb1_score"], reverse=True)
