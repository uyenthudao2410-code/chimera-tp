"""Receiver-local Linux guest entry point, launched only inside the peer guard unit."""

import json
import subprocess
import sys

from .. import peer_guard
from . import Rejected, canonical


def command(*worker_args):
    try:
        policy = peer_guard.launch_policy(peer_guard.DEFAULT_ROOT)
    except (OSError, ValueError, peer_guard.AdmissionDeferred) as exc:
        raise Rejected("receiver_guard_unavailable", 503) from exc
    return peer_guard.limited_command([sys.executable, "-m", __name__, *worker_args], policy)


def guarded_replay(samples, baseline):
    try:
        payload = {"task": "replay", "samples": samples, "baseline": baseline}
        p = subprocess.run(command(), input=canonical(payload), capture_output=True, check=False, timeout=8)
        if p.returncode:
            raise Rejected("receiver_guard_unavailable", 503)
        data = json.loads(p.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise Rejected("guarded_replay_deferred", 503) from exc
    if "error" in data:
        raise Rejected("guarded_replay_deferred", 503)
    return data


def main():
    try:
        with peer_guard.reserve(peer_guard.DEFAULT_ROOT):
            if sys.argv[1:] == ["--framed"]:
                from .wasm_worker import run_framed
                run_framed()
                return
            params = json.loads(sys.stdin.buffer.read(2 * 1024**2))
            if params.get("task") == "replay":
                from .evolution import replay
                result = replay(params["samples"], params["baseline"])
            else:
                from .wasm_worker import execute
                result = execute(params)
    except peer_guard.AdmissionDeferred:
        result = {"error": "receiver_guard_deferred"}
    except Exception:  # noqa: BLE001 - child boundary returns a stable generic failure.
        result = {"error": "sandbox_rejected"}
    print(json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    main()
