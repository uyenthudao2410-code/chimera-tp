"""Exercise one installed observer against 99 distinct signed HTTP responders on loopback."""

from __future__ import annotations

import argparse
import json
import selectors
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

from verify_genesis import Replica, api, until

from chimera_tp.platform.genesis import Rejected
from chimera_tp.platform.genesis.trust import Authority
from chimera_tp.platform.genesis.wire import receive, response


class Responder:
    def __init__(self, directory, observer, index, tensor):
        self.auth = Authority(directory)
        self.auth.enroll(observer.key, observer.base)
        self.beacon = {"name": f"fixture-{index}", "grant": None,
                       "tensor": {**tensor, "power": "24x7", "uptime_s": 10**8 - 3600 * index}}
        self.offline = threading.Event()

    def answer(self, conn):
        with conn:
            try:
                conn.settimeout(2)
                if self.offline.is_set():
                    return
                def gate(method, path, _headers):
                    if method != "POST" or path != "/v1/genesis/peer":
                        raise Rejected("unexpected_fixture_route")
                req = receive(conn, request=True, admit_headers=gate)
                pin, msg = self.auth.unseal(json.loads(req.data))
                action = msg["action"]
                if action == "heartbeat":
                    body = self.beacon
                elif action == "spore":
                    body = {"spore": None}
                else:
                    body = {"error": "fixture_only_serves_membership", "status": 403}
                out, _ = self.auth.seal(pin["key"], action, body, msg["nonce"])
                response(conn, 200, out)
            except (Rejected, OSError):
                return


def measure(installed, hold_seconds=5):
    if not 5 <= hold_seconds <= 300:
        raise ValueError("hold_seconds must be between 5 and 300")
    with tempfile.TemporaryDirectory(prefix="genesis-members-") as root_name, ExitStack() as stack:
        root = Path(root_name)
        observer = Replica(stack, root, "observer", installed=installed)
        tensor = observer.initial["nodes"][0]["tensor"]
        listeners = stack.enter_context(selectors.DefaultSelector())
        peers = {}
        for index in range(99):
            peer = Responder(root / f"peer-{index}", observer, index, tensor)
            stack.callback(peer.auth.close)
            listener = stack.enter_context(socket.socket())
            listener.bind(("127.0.0.1", 0))
            listener.listen(16)
            listeners.register(listener, selectors.EVENT_READ, peer)
            peers[peer.auth.id] = (peer, f"http://127.0.0.1:{listener.getsockname()[1]}")

        pool = stack.enter_context(ThreadPoolExecutor(max_workers=8))
        stop = threading.Event()

        def serve():
            while not stop.is_set():
                for key, _ in listeners.select(0.1):
                    conn, _ = key.fileobj.accept()
                    pool.submit(key.data.answer, conn)

        thread = threading.Thread(target=serve, name="genesis-test-responders")
        thread.start()
        stack.callback(thread.join)
        stack.callback(stop.set)

        for key, (_, origin) in peers.items():
            api(observer.base, "/v1/genesis/enroll", {"key": key, "url": origin, "ring": 1})
        start = time.monotonic()

        rss_samples = []

        def live():
            status = api(observer.base, "/v1/genesis/status")
            rss_samples.append(observer.meter.memory_info().rss)
            return sum(n["online"] for n in status["nodes"]), status["topology"]

        highest = 0
        def complete():
            nonlocal highest
            count, topology = live()
            highest = max(highest, count)
            return topology if count == 100 else None

        try:
            election = until(complete, 45)
        except RuntimeError as exc:
            raise RuntimeError(f"authenticated membership reached {highest}/100") from exc
        converged = time.monotonic()
        minimum = 100
        while time.monotonic() - converged < hold_seconds:
            minimum = min(minimum, live()[0])
            time.sleep(0.12)
        primary, standby = election["primary"], election["standby"]
        if primary not in peers or standby not in peers or minimum < 100:
            raise RuntimeError(f"unstable membership, minimum={minimum}")
        lost = time.monotonic()
        peers[primary][0].offline.set()

        def replaced():
            count, topology = live()
            return count == 99 and topology["primary"] == standby

        until(replaced, 8)
        failover = time.monotonic() - lost
        result = {"observer": "installed_wheel" if installed else "checkout", "authenticated_http_responders": len(peers),
                  "observation_seconds": hold_seconds, "minimum_live": minimum,
                  "rss_samples": len(rss_samples), "observer_rss_bytes": rss_samples[-1],
                  "observer_max_sampled_rss_bytes": max(rss_samples),
                  "convergence_after_enrollment_ms": round(1000 * (converged - start), 2),
                  "failover_ms": round(1000 * failover, 2)}
        print(json.dumps(result, indent=2), flush=True)
        if failover >= 3:
            raise RuntimeError("hub_takeover_exceeded_3_seconds")
        if max(rss_samples) >= 25_000_000:
            raise RuntimeError("observer_reached_25_decimal_MB")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", action="store_true", help="exercise the installed observer")
    parser.add_argument("--hold-seconds", type=int, default=5, help="hold all leases for 5 to 300 seconds")
    args = parser.parse_args()
    measure(args.installed, args.hold_seconds)
