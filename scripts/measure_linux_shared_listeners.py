"""Exercise two generations of the real Linux daemon on one set of service-manager sockets."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import select
import subprocess
import tempfile
import time
from unittest.mock import patch

from scripts import measure_linux_phantom_handoff as handoff
from chimera_tp.hyper_wire import HedgedRpcClient


def held_listeners(process, expected):
    """Compare kernel socket identities, including their type, rather than port numbers."""
    held = set()
    for fd in Path(f"/proc/{process.pid}/fd").iterdir():
        try:
            target = str(fd.readlink())
        except FileNotFoundError:
            continue
        if target.startswith("socket:[") and target.endswith("]"):
            held.add(int(target[8:-1]))
    missing = [name for name, inode in expected.items() if inode not in held]
    if missing:
        raise RuntimeError(f"PID {process.pid} lost inherited sockets: {missing}")
    return {"pid": process.pid, "matched": len(expected)}


def beacon(port, path, owner):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", path, headers={"Connection": "close", "Cache-Control": "no-store"})
        response = connection.getresponse()
        data = response.read(512 * 1024)
        if response.status != 200:
            raise ValueError(f"HTTP {response.status}")
        identity = json.loads(data)
        if (identity["node_name"], identity["pid"]) != ("activation-fixture", owner.pid):
            raise ValueError(f"unexpected beacon identity for PID {owner.pid}")
    finally:
        connection.close()


def traffic_probe(stage, ports, owner):
    """Use fresh connections to expose acceptance by a generation lacking a direct session."""
    rows = {}
    for name, total in (("reverse_http", 12), ("egress", 1), ("rpc4", 1), ("rpc6", 1)):
        errors = []
        for sequence in range(total):
            tag = f"{stage}-{name}-{sequence}"
            try:
                if name in {"reverse_http", "egress"}:
                    target = f"/.well-known/chimera.json?probe={tag}"
                    if name == "egress":
                        target = f"http://127.0.0.1:{ports['anchor']}{target}"
                    beacon(ports[name], target, owner)
                else:
                    ip = "127.0.0.1" if name == "rpc4" else "::1"
                    client = HedgedRpcClient([(ip, ports[name])], retry_after_ms=30_000)
                    try:
                        body = tag.encode("ascii")[:32]
                        reply, _, _ = client.call(body, timeout_s=2)
                        if reply != b"CHIMERA-PONG:" + body:
                            raise ValueError("UDP response differs from request")
                    finally:
                        client.close()
            except (OSError, ValueError, KeyError, http.client.HTTPException) as exc:
                errors.append({"request": sequence, "type": type(exc).__name__, "message": str(exc)})
        rows[name] = {"sent": total, "passed": total - len(errors), "errors": errors}
    return {"stage": stage, "owner_pid": owner.pid, "checks": rows}


def wake_with_queued_request(old, new, anchor):
    """Queue on the common anchor while the incumbent still owns established streams."""
    if handoff.command(old, "pause") != "pause":
        raise RuntimeError("incumbent failed to pause")
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", anchor, timeout=6)) as queued:
        queued.request("GET", "/.well-known/chimera.json", headers={"Connection": "close"})
        ready, _, _ = select.select([new.stdout], [], [], 15)
        if not ready or new.stdout.readline().strip() != b"ready":
            raise RuntimeError("cold successor failed to claim the shared listeners")
        if handoff.command(old, "resume") != "resume":
            raise RuntimeError("incumbent failed to resume after prewarm")
        response = queued.getresponse()
        if response.status != 200 or json.loads(response.read())["pid"] != old.pid:
            raise RuntimeError("incumbent lost the queued request during prewarm")


def measure_shared(work, binary):
    fixture = handoff.fixture
    names = (*fixture.TCP, *fixture.UDP)
    old_payload, new_payload = [hashlib.shake_256(label).digest(131072) for label in (b"incumbent", b"successor")]
    middle, last = len(old_payload) // 2, 3 * len(old_payload) // 4
    with contextlib.ExitStack() as stack:
        sockets = {name: handoff.listener(stack, name) for name in names}
        fds = tuple(s.fileno() for s in sockets.values())
        inodes = {name: os.fstat(s.fileno()).st_ino for name, s in sockets.items()}
        if len(set(inodes.values())) != len(names):
            raise RuntimeError("fixture listener identities overlap")
        app = handoff.listener(stack, "application")
        ports = {name: s.getsockname()[1] for name, s in sockets.items()}
        ports["application"] = app.getsockname()[1]
        anchor = ports["anchor"]
        secret = os.urandom(32).hex()
        stack.enter_context(patch.dict(os.environ, {"CHIMERA_PEER_SECRET": secret}))

        logs = {role: stack.enter_context(tempfile.TemporaryFile()) for role in ("old", "new")}

        def generation(role):
            home = stack.enter_context(tempfile.TemporaryDirectory(dir=work))
            env = dict(os.environ, HOME=home, PYTHONPATH=str(handoff.ROOT), PYTHONDONTWRITEBYTECODE="1",
                       PYTHONNOUSERSITE="1", CHIMERA_FIXTURE_PORTS=json.dumps(ports),
                       CHIMERA_REQUIRE_PEER_AUTH="1", CHIMERA_PEER_SECRET=secret,
                       CHIMERA_FIXTURE_ANCHOR_CONTROL="1", CHIMERA_FIXTURE_SHUTDOWN_TRACE="1")
            return handoff.launch(stack, binary, role, fds, env, log=logs[role])

        old = generation("old")
        held = {"old_before": held_listeners(old, inodes)}
        keepalive = stack.enter_context(contextlib.closing(http.client.HTTPConnection("127.0.0.1", anchor, timeout=5)))
        original_http = handoff.read_keepalive_beacon(keepalive, old.pid)
        old_client, old_tx, old_rx = handoff.open_stream(stack, ports, app, reverse_ports=(anchor,))
        old_data, new_data = bytearray(), bytearray()
        handoff.transfer(old_tx, old_rx, old_payload[:middle], old_data)
        checks = [traffic_probe("incumbent", ports, old)]
        new = generation("new")
        held["native_before"] = held_listeners(new, inodes)
        cold_kib = fixture.rss_kib(new.pid)
        started = time.perf_counter()
        wake_with_queued_request(old, new, anchor)
        warm_ms = round((time.perf_counter() - started) * 1000, 3)
        held["old_overlap"], held["new_overlap"] = (held_listeners(p, inodes) for p in (old, new))
        checks.append(traffic_probe("standby_without_session", ports, old))
        promotion = handoff.change_owner(anchor, old, new)
        # The peer still has the incumbent's session while its new offer is pending.
        checks.append(traffic_probe("promoted_before_new_offer", ports, new))
        new_client, new_tx, new_rx = handoff.open_stream(stack, ports, app, reverse_ports=(anchor,))
        handoff.transfer(new_tx, new_rx, new_payload[:middle], new_data)
        checks.append(traffic_probe("two_direct_sessions", ports, new))
        promoted_auth = handoff.auth_check(anchor, secret)
        rollback = handoff.change_owner(anchor, new, old)
        checks.append(traffic_probe("rollback", ports, old))
        handoff.transfer(old_tx, old_rx, old_payload[middle:], old_data)
        handoff.transfer(new_tx, new_rx, new_payload[middle:last], new_data)
        if handoff.read_keepalive_beacon(keepalive, old.pid) is not original_http:
            raise RuntimeError("original HTTP socket changed during rollback")
        final_switch = handoff.change_owner(anchor, old, new)
        keepalive.close()
        handoff.finish_stream(old_tx, old_rx)
        deadline = time.monotonic() + 6
        while int(handoff.command(old, "streams")):
            if time.monotonic() >= deadline:
                raise RuntimeError("incumbent application stream did not drain")
            time.sleep(.025)
        old_client.close()
        before_retirement = {role: fixture.rss_kib(p.pid) for role, p in (("old", old), ("new", new))}
        try:
            old_exit = handoff.stop_process(old)
        except subprocess.TimeoutExpired:
            old_exit = old.returncode
        logs["old"].seek(0)
        old_trace = logs["old"].read().decode(errors="replace")
        if "Timeout (" in old_trace:
            old_trace = old_trace[old_trace.index("Timeout ("):]
        held["survivor"] = held_listeners(new, inodes)
        handoff.transfer(new_tx, new_rx, new_payload[last:], new_data)
        checks.append(traffic_probe("retired_incumbent", ports, new))
        reconnects = [client.status()["reconnect_count"] for client in (old_client, new_client)]
        passed = all(row["passed"] == row["sent"] for stage in checks for row in stage["checks"].values())
        return {
            "mode": "all_fixed_listeners", "inode": inodes, "held": held,
            "functional_probes": checks, "traffic_ok": passed and old_exit == 0, "cold_kib": cold_kib,
            "incumbent_exit": old_exit, "shutdown_trace": old_trace[-9000:] if old_exit else "",
            "rss_kib_before_retirement": before_retirement, "prewarm_ms": warm_ms,
            "switch_ms": [promotion, rollback, final_switch], "promoted_auth": promoted_auth,
            "reconnections": reconnects, "keepalive_preserved": True,
            "same_stream_complete": old_data == old_payload and new_data == new_payload and reconnects == [0, 0],
            "received_bytes": [len(old_data), len(new_data)],
            "received_sha256": [hashlib.sha256(body).hexdigest() for body in (old_data, new_data)],
            "survivor_image": str(Path(f"/proc/{new.pid}/exe").resolve(strict=True)),
        }
