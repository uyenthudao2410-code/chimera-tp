"""Measure a cold IBLT and warm generation-3 handoff through a real SSH or WSL stream."""

import argparse
import base64
import io
import json
from pathlib import Path
import random
import shlex
import socket
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from chimera_tp.platform.frontier import crystal_exchange, tala_delta, tala_exchange
from chimera_tp.platform.frontier.tala_rom import AnchorROM


# The Linux receiver uses the deployed peer guard and law-5 resource policy.
# Only the four experimental Python modules and synthetic bytes are staged in
# a TemporaryDirectory. Nothing is installed in the peer's running release.
_LINUX = """
import base64, contextlib, json, os, pathlib, socket, sys, tempfile, zipfile, io
from chimera_tp.platform import peer_guard
from chimera_tp.platform import frontier
guard = peer_guard.reserve(peer_guard.DEFAULT_ROOT) if sys.argv[1] == "peer" else contextlib.nullcontext()
try:
    with guard, tempfile.TemporaryDirectory(prefix="tala-trial-") as tmp:
        payload = base64.b64decode(sys.stdin.buffer.readline(), validate=False)
        with zipfile.ZipFile(io.BytesIO(payload)) as overlay:
            overlay.extractall(tmp)
        frontier.__path__.insert(0, tmp)
        from chimera_tp.platform.frontier.tala_rom import AnchorROM
        from chimera_tp.platform.frontier.tala_exchange import offer, serve
        with AnchorROM(pathlib.Path(tmp) / "db") as store:
            for line in sys.stdin.buffer:
                msg = json.loads(line)
                if msg["op"] == "full":
                    import hashlib
                    data = base64.b64decode(msg["content"], validate=True)
                    reply = dict(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data),
                                 generation=msg["generation"])
                elif msg["op"] == "forward":
                    reply = offer(store, msg["stream"], msg["name"], msg["generation"])
                    reply["forwarded_by"] = socket.gethostname()
                else:
                    reply = serve(store, msg)
                print(json.dumps(reply, separators=(",",":")), flush=True)
except peer_guard.AdmissionDeferred as exc:
    print(json.dumps(exc.as_dict()), flush=True)
"""

_LAUNCH = """
import json, os, pathlib, sys, urllib.request
b = json.load(urllib.request.urlopen("http://127.0.0.1:9780/.well-known/chimera.json", timeout=3))
p = pathlib.Path(b["runtime_source_dir"])
if p.name == "chimera_tp":
    p = p.parent
sys.path.insert(0, str(p))
from chimera_tp.platform import peer_guard
policy = peer_guard.launch_policy(peer_guard.DEFAULT_ROOT)
command = peer_guard.limited_command(["env", "PYTHONPATH="+str(p), sys.executable,
                                     "-B", "-c", sys.argv[1], "peer"], policy)
os.execvp(command[0], command)
"""


def receiver(peer):
    if peer == "wsl":
        import re

        windows = ROOT.as_posix()
        if not re.match(r"^[A-Za-z]:/", windows):
            raise ValueError("WSL trial expects a Windows drive path")
        mounted = "/mnt/" + windows[0].lower() + windows[2:]
        return ["wsl", "-d", "Ubuntu", "--", "env", "PYTHONPATH=" + mounted,
                "python3", "-B", "-c", _LINUX, "wsl"]
    if peer != "svhome":
        raise ValueError("unknown receiver")
    payload = shlex.join(["python3", "-B", "-c", _LAUNCH, _LINUX])
    return ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
            "-o", "ServerAliveInterval=4", "-o", "ServerAliveCountMax=2", "svhome", payload]


def run(peer, *, forward=False):
    rng = random.Random(7892)
    base = rng.randbytes(32768)
    value = base[:17000] + b"round three" + base[17003:]
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in ("tala_rom", "tala_delta", "tala_exchange", "tala_spine"):
            path = ROOT / "chimera_tp/platform/frontier" / (name + ".py")
            archive.write(path, path.name)
    with tempfile.TemporaryDirectory() as tmp, AnchorROM(tmp) as sender:
        sender.pin_many("trial", [("snapshot", base)])
        for i, target in enumerate((base + b"first", base + b"second", value), 1):
            sender.append("trial", "snapshot", i, target)
        # Precompose the deterministic empty-inventory request. The live
        # receiver's actual request must match before accepting the measurement.
        with AnchorROM(Path(tmp) / "empty") as empty:
            req = crystal_exchange.pull_request(empty, cells=16)
        expected = tala_delta.digest(base)
        reply = crystal_exchange.pull_reply(sender, req)
        offer = tala_exchange.offer(sender, "trial", "snapshot", 3)
        messages = [
            dict(op="inventory", cells=16),
            dict(op="sync", request=tala_exchange.encode(req), reply=tala_exchange.encode(reply),
                 trusted={expected: expected}),
            dict(op="stage", stream="trial", name="snapshot", checkpoint=True,
                 manifest=offer["manifest"], wire=offer["wire"]),
            dict(op="full", content=tala_exchange.encode(value), generation=3),
        ]
        if forward:
            messages.append(dict(op="forward", stream="trial", name="snapshot", generation=3))
        def frame(m):
            return json.dumps(m, separators=(",", ":")).encode("ascii") + b"\n"
        frames = [frame(m) for m in messages]
        bootstrap = base64.b64encode(bundle.getvalue()) + b"\n"
        proc = subprocess.run(receiver(peer), input=bootstrap + b"".join(frames),
                              cwd=ROOT, capture_output=True, timeout=50)
        lines = proc.stdout.splitlines(keepends=True)
        if len(lines) == 1:
            deferred = json.loads(lines[0])
            if deferred.get("decision") == "defer":
                return dict(peer=peer, status="deferred", reason=deferred["reason"])
        if proc.returncode or len(lines) != len(messages):
            raise RuntimeError(proc.stderr[-1500:].decode(errors="replace"))
        answers = [json.loads(line) for line in lines]
        if (answers[0].get("request") != tala_exchange.encode(req) or answers[1].get("inserted") != 1
                or answers[2] != answers[3] or answers[2]["sha256"] != tala_delta.digest(value)):
            raise ValueError("independent full-context digest and reconstructed stage disagree")
        totals = [len(a) + len(b) for a, b in zip(frames, lines)]
        hop = {}
        if forward:
            forwarded = answers[-1]
            if forwarded["wire"] != offer["wire"] or forwarded["manifest"] != offer["manifest"]:
                raise ValueError("Linux peer produced a different forwarding frame")
            hop["forward"] = forwarded
        return dict(peer=peer, status="verified", generation=3, frame_bytes=offer["frame_bytes"],
                    source_host=socket.gethostname(), raw_snapshot_bytes=len(value),
                    cold_sync_wire_bytes=sum(totals[:2]), warm_wire_bytes=totals[2],
                    full_wire_bytes=totals[3], warm_ratio=totals[3] / totals[2],
                    cold_and_first_stage_bytes=sum(totals[:3]), sha256=answers[2]["sha256"],
                    temporary_bootstrap_bytes=len(bootstrap), transport="SSH" if peer=="svhome" else "WSL pipe",
                    byte_scope="bidirectional application frames including JSON/base64/newlines", **hop)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("peer", choices=["wsl", "svhome"])
    p.add_argument("--receipt", type=Path)
    p.add_argument("--forward", action="store_true")
    args = p.parse_args()
    result = run(args.peer, forward=args.forward)
    if args.receipt:
        with args.receipt.open("x", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
    print(json.dumps(result))
