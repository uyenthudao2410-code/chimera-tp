"""Exercise a release's host argument forwarding with an in-memory recording peer.

Never opens a connection or invokes power management. Calls the unbound
handler on a recording double. Run in a fresh interpreter for each release.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit


CASES = ({}, {"awake_minutes": 0, "monitor_off": False, "enable_auto_sleep": False},
         {"awake_minutes": 47, "monitor_off": True, "enable_auto_sleep": True})


def exercise(handle_post):
    seen = []

    def record(**options):
        seen.append(options)
        return {"ok": True}

    peer = SimpleNamespace(verify_peer_auth=lambda *a, **k: True, remote_power_control=record)
    owner = SimpleNamespace(mycelium=peer)
    route = urlsplit("/v1/topology/remote-power")
    result = []
    for extra in CASES:
        body = dict(extra, action="status", target_peer="fixture", dry_run=True)
        code, response = handle_post(owner, route, json.dumps(body).encode(), {}, "127.0.0.1")
        if code != 200 or not response.get("ok") or len(seen) != len(result) + 1:
            raise ValueError("handler failed to reach the recording peer once")
        result.append(seen[-1])
    peer.verify_peer_auth = lambda *a, **k: False
    code, response = handle_post(owner, route, b'{"action":"status","dry_run":true}', {}, "127.0.0.1")
    if code != 403 or response["ok"] or len(seen) != len(CASES):
        raise ValueError("denied request reached the peer")
    return result


def validate(payload, *, legacy=False):
    expected = []
    for extra in CASES:
        options = dict(action="status", target_peer="fixture", force=False,
                       verify_timeout_s=45.0, idle_threshold_s=900.0,
                       enable_auto_sleep=extra.get("enable_auto_sleep"), delay_s=1.5, dry_run=True)
        if not legacy:
            options.update(awake_minutes=extra.get("awake_minutes", 0),
                           monitor_off=extra.get("monitor_off", False))
        expected.append(options)
    if json.dumps(expected, sort_keys=True) != json.dumps(payload, sort_keys=True):
        raise ValueError("host argument forwarding changed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--legacy", action="store_true", help="reproduce the two dropped arguments")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    root = args.release.resolve()
    sys.path.insert(0, str(root))
    from chimera_tp.platform import substrate

    source = Path(substrate.__file__).resolve()
    if source != root / "chimera_tp/platform/substrate.py":
        raise RuntimeError("unexpected import location")
    rows = exercise(substrate.PlatformSubstrate.handle_post)
    validate(rows, legacy=args.legacy)
    result = dict(epoch=root.name, source=hashlib.sha256(source.read_bytes()).hexdigest(), rows=rows,
                  script=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), denied=True)
    with args.out.open("x", encoding="utf8") as target:
        json.dump(result, target, allow_nan=False, separators=(",", ":"))
    print(result["epoch"], result["source"], result["script"], len(rows), "denied", result["denied"])


if __name__ == "__main__":
    main()
