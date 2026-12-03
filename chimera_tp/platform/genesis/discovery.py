"""Discover signed, owner-enrolled node identities on the local link."""

from __future__ import annotations

import json
import select
import socket
import threading
import time

from . import canonical, fields, hex_id, integer

GROUP = "239.255.97.80"
PORT = 39780


class LocalLink:
    def __init__(self, service, port):
        self.s = service
        self.port = port
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.seen = {}
        self.beacons = 0
        self.last_error = None
        self.thread = threading.Thread(target=self._loop, daemon=True, name="genesis-discovery")
        self.thread.start()

    def receive(self, raw, host):
        if self.s.mode != "federated" or len(raw) > 1024:
            return
        msg = json.loads(raw)
        author = hex_id(msg.get("author"))
        if author == self.s.auth.id:
            return
        pin = next((p for p in self.s.auth.peers() if p["key"] == author), None)
        if pin and pin["ring"] == 3:
            return
        # Limit active candidates before performing a public key operation.
        with self.lock:
            if not pin and author not in self.seen and len(self.seen) >= 100:
                return
        body = self.s.auth.verify(msg, "link-beacon", author)
        fields(body, ("port", "ts"))
        port = integer(body["port"], 1, 65535, "port")
        if abs(time.time() - body["ts"]) > 10:
            return
        ip = socket.inet_ntoa(socket.inet_aton(host))
        url = f"http://{ip}:{port}"
        with self.lock:
            self.seen[author] = (time.monotonic(), url)
            self.beacons += 1

    def candidates(self):
        if self.s.mode != "federated":
            return []
        known = {p["key"] for p in self.s.auth.peers()}
        with self.lock:
            return [{"key": k, "url": u} for k, (ts, u) in self.seen.items()
                    if k not in known and time.monotonic() - ts <= 8]

    def route(self, pin):
        with self.lock:
            record = self.seen.get(pin["key"])
        if not record or time.monotonic() - record[0] > 8:
            return pin["url"]
        # Keep TLS hostname/certificate semantics on explicitly configured HTTPS origins.
        return pin["url"] if pin["url"].startswith("https://") else record[1]

    def _open(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("", PORT))
            group = socket.inet_aton(GROUP) + socket.inet_aton("0.0.0.0")
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, group)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
            return s
        except BaseException:
            s.close()
            raise

    def _loop(self):
        while not self.stop.is_set():
            if self.s.mode != "federated":
                with self.lock:
                    self.seen.clear()
                self.stop.wait(0.25)
                continue
            try:
                with self._open() as sock:
                    last_tx = 0
                    self.last_error = None
                    while not self.stop.is_set() and self.s.mode == "federated":
                        now = time.monotonic()
                        if now - last_tx >= 2:
                            port = self.port()
                            if port:
                                msg = self.s.auth.sign("link-beacon", {"port": port, "ts": int(time.time())})
                                sock.sendto(canonical(msg), (GROUP, PORT))
                            last_tx = now
                            with self.lock:
                                self.seen = {k: v for k, v in self.seen.items() if now - v[0] < 8}
                        if select.select([sock], [], [], 0.2)[0]:
                            raw, addr = sock.recvfrom(1025)
                            try:
                                self.receive(raw, addr[0])
                            except (ValueError, KeyError, TypeError, AttributeError):
                                continue
            except OSError as exc:
                self.last_error = str(exc)[:128]
                self.stop.wait(5)

    def close(self):
        self.stop.set()
        self.thread.join()
