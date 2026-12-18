"""Repeatable Microsoft RDP vs CHIMERA video trials on an isolated GNOME desktop.

Only a loopback transport, a disposable display and the six fixed test keys are
supported. A missing marker, guest interruption or missing measurement is a
failed trial. Refuse to overwrite an existing result.
"""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

from .display_clients import MicrosoftClient, WebClient, chrome
from .display_transport import Channel, stage


def client_binary(directory):
    sdk = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft SDKs/Windows/v10.0A/bin/NETFX 4.8 Tools/x64"
    win = Path(os.environ["WINDIR"])
    compiler = win / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    library = win / "System32/mstscax.dll"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "DisplayRdp.exe"
    source = Path(__file__).with_name("DisplayRdp.cs")
    if not (directory / "AxRemote.dll").is_file() or not (directory / "MSTSCLib.dll").is_file():
        subprocess.run([str(sdk / "aximp.exe"), str(library), "/out:" + str(directory / "AxRemote.dll"),
                        "/silent"], check=True, timeout=40)
    subprocess.run([
        str(compiler), "/nologo", "/platform:x64", "/target:exe", "/optimize+", "/out:" + str(target),
        "/r:" + str(directory / "AxRemote.dll"), "/r:" + str(directory / "MSTSCLib.dll"),
        "/r:System.Drawing.dll", "/r:System.Windows.Forms.dll", str(source),
    ], check=True, timeout=30)
    return target, hashlib.sha256(library.read_bytes()).hexdigest()


def observe(client, duration):
    deadline = time.monotonic() + duration
    while True:
        client.poll()
        if any(ev[1] in {"disconnect", "fatal", "no_marker"} for ev in client.events):
            raise RuntimeError(f"viewer disconnected: {client.events[-2:]}")
        if client.channel.proc.poll() is not None:
            raise RuntimeError("display guest ended early")
        if time.monotonic() >= deadline:
            return
        time.sleep(.012)


def wait_frame(client, expected, start, timeout=3):
    deadline = time.monotonic() + timeout
    while True:
        observe(client, 0)
        for event in client.events[start:]:
            if event[1] != "frame":
                continue
            if event[2] == expected:
                return event[0]
            if (event[2] >> 10) == (expected >> 10) and event[2] > expected:
                raise ValueError("input sequence skipped or duplicated")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"missing marker {expected:#06x} after {client.events[-2:]}")
        time.sleep(.009)


def phase(client, result, name):
    result["phases"][name] = [client.channel.rx, client.channel.tx, time.perf_counter_ns()]


def exercise(client, args, result):
    phase(client, result, "start")
    client.start()
    wait_frame(client, 0xa000, 0, 16)
    phase(client, result, "first")
    observe(client, args.settle)
    frame = client.snapshot()
    result["image_sha256"] = hashlib.sha256(frame).hexdigest()
    # Both clients receive one reset before the measured sequence. The guest
    # reports whether its initially keyboard-less seat consumed that first key.
    client.key("r")
    observe(client, .35)
    phase(client, result, "typing")
    for i in range(args.keys):
        index = len(client.events)
        client.key("a")
        wait_frame(client, 0xa001 + i, index)
        observe(client, .055 + .007 * (i % 4))
    observe(client, .26)
    snapshots = []
    sample_count = getattr(args, "samples", 0)
    for key in args.modes:
        phase(client, result, key)
        index = len(client.events)
        client.key(key)
        if sample_count:
            # Fixed offsets from the input on both clients, independent of
            # how many frames the codec supplies. Verify the actual marker
            # in the PNG afterwards. Keep all attempts, including repeats.
            started = time.monotonic()
            for number in range(1, sample_count + 1):
                when = started + args.seconds * number / (sample_count + 1)
                observe(client, max(0, when - time.monotonic()))
                at = (time.monotonic() - started) * 1000
                snapshots.append((at, client.snapshot()))
        target = 0xa000 | (("sdvf".index(key) + 1) << 10) | (args.rate * args.seconds)
        wait_frame(client, target, index, timeout=args.seconds + 6)
        observe(client, args.rest)
    phase(client, result, "finish")
    return frame, client.snapshot(), snapshots


def trial(args, protocol, archive, result, program):
    from .display_analysis import picture_quality, summarize

    with (chrome() if protocol == "web" else contextlib.nullcontext()) as browser:
        sample_count = getattr(args, "samples", 0)
        standby = getattr(args, "standby", None)
        if standby and "tree_sha256" not in result:
            result.update(standby=list(standby), tree_sha256=source_tree())
        channel = Channel(
            args.peer, archive, protocol, args.rate, args.seconds, trace=args.trace,
            export_page=bool(sample_count and args.modes in ("s", "d")),
            guest_start=getattr(args, "guest_start", "cold"), standby=standby,
        )
        if browser:
            result["chrome"] = browser.version
        renderer = getattr(args, "rdp_renderer", "default")
        web_input = getattr(args, "web_input", "protocol")
        result["web_input"] = web_input
        poll_ms = getattr(args, "poll_ms", 12)
        result["poll_ms"] = poll_ms
        client = (WebClient(channel, browser, web_input, poll_ms=poll_ms) if browser
                  else MicrosoftClient(channel, program, renderer, poll_ms=poll_ms))
        try:
            channel.start()
            try:
                frame, final, snapshots = exercise(client, args, result)
            finally:
                client.close()
        finally:
            channel.close()
            result.update(
                observer=client.stats, events=client.events, errors=client.errors,
                guest=channel.metadata, rx=channel.rx, tx=channel.tx,
                guest_exit=channel.proc.returncode if channel.proc else None,
                admission=[s for s in channel.messages if s.startswith(("admission", "capacity", "deferred"))],
            )
            if not channel.reference or result["guest_exit"] != 0:
                result["diagnostic"] = [s for s in channel.messages if "password" not in s.lower()][-15:]
        if (client.errors or channel.proc.returncode != 0
                or client.stats.get("exit_code", 0) or not channel.reference):
            raise RuntimeError("incomplete client, guest or reference")
        resources = channel.metadata.get("resources", {})
        if (resources.get("standby") != result.get("standby")
                or resources.get("tree_sha256") != result.get("tree_sha256")):
            raise RuntimeError("guest did not use the expected installation")
        if client.stats.get("poll_ms") != poll_ms:
            raise RuntimeError("observer did not confirm the marker interval")
        if protocol == "rdp" and [e[2] for e in client.events if e[1] == "renderer"] != [renderer]:
            raise RuntimeError("RDP client did not confirm presentation settings")
        if not channel.final_reference:
            raise RuntimeError("missing final source image")
        result["quality"] = picture_quality(frame, channel.reference)
        result["final_quality"] = picture_quality(final, channel.final_reference, full=True)
        if sample_count:
            from .display_quality import evaluate

            result["motion_quality"] = evaluate(
                snapshots, args.modes, args.rate * args.seconds, result["final_quality"]["source_sha256"],
                page_png=channel.test_page,
            )
        result["summary"] = summarize(result)
        result["ok"] = True


def source_tree():
    from chimera_tp.omega_spine.release_conductor import _compute_tree_manifest

    package = Path(__file__).resolve().parents[1] / "chimera_tp"
    return _compute_tree_manifest(package)[0]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--standby", nargs=2, metavar=("EPOCH", "RECEIPT"),
                   help="run the exact precompiled installation inside the private guest")
    p.add_argument("--trace", action="store_true", help="isolated timing diagnostics, exclude from comparisons")
    p.add_argument("--samples", type=int, default=0, choices=range(11),
                   help="separate quality diagnostic, capture 1–10 in-motion frames in a single scene")
    p.add_argument("--peer", default="svhome")
    p.add_argument("--rdp-renderer", choices=("default", "software"), default="default")
    p.add_argument("--guest-start", choices=("cold", "quiet"), default="cold")
    p.add_argument("--web-input", choices=("keyboard", "protocol"), default="keyboard",
                   help="time actual browser keydown or the older direct hotkey adapter")
    p.add_argument("--protocol", choices=("rdp", "web"), required=True)
    p.add_argument("--native", type=Path, help="optional Linux PipeWire sidecar")
    p.add_argument("--codec", type=Path, help="optional Linux x264 sidecar")
    p.add_argument("--rate", type=int, choices=(15, 24, 30, 60), default=30)
    p.add_argument("--poll-ms", type=int, choices=(4, 8, 12), default=12)
    p.add_argument("--seconds", type=int, choices=range(2, 16), default=3)
    p.add_argument("--keys", type=int, choices=range(1, 101), default=24)
    p.add_argument("--settle", type=float, default=1.8)
    p.add_argument("--rest", type=float, default=.8)
    p.add_argument("--modes", default="sdv")
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args()
    if args.standby and not (args.native and args.codec):
        p.error("--standby needs both native libraries for verification")
    if args.samples and (args.trace or len(args.modes) != 1):
        p.error("use one motion and no timing trace when measuring image quality")
    if not args.modes or len(set(args.modes)) != len(args.modes) or set(args.modes) - set("sdvf"):
        p.error("modes must be unique members of sdvf")
    if not .2 <= args.rest <= 4 or not .2 <= args.settle <= 5:
        p.error("invalid rest or settle duration")
    if args.out.exists():
        p.error("result already exists")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    program = None
    config = {k: v for k, v in vars(args).items() if k not in ("out", "native", "codec")}
    if args.codec:
        config["codec_sha256"] = hashlib.sha256(args.codec.read_bytes()).hexdigest()
    if args.native:
        config["capture_sha256"] = hashlib.sha256(args.native.read_bytes()).hexdigest()
    result = dict(config, at=datetime.now(timezone.utc).isoformat(), phases={}, ok=False)
    try:
        if args.protocol == "rdp":
            program, result["mstscax_sha256"] = client_binary(args.out.resolve().parent)
        archive = stage(args.peer, native=args.native, codec=args.codec)
        result["bundle_sha256"] = Path(archive).stem
        trial(args, args.protocol, archive, result, program)
        if args.samples:
            print(json.dumps({k: v for k, v in result["motion_quality"].items() if k != "samples"}))
        print(json.dumps({"ok": True, "summary": result["summary"], "quality": result["quality"],
                          "final_quality": result["final_quality"], "resources": {
                              k: v for k, v in result["guest"]["resources"].items() if k != "trace"
                          }}, ensure_ascii=True))
    except Exception as exc:
        result["failure"] = f"{type(exc).__name__}: {str(exc)[:500]}"
        print(json.dumps({k: result.get(k) for k in ("failure", "admission", "guest_exit", "diagnostic")}))
        raise
    finally:
        with args.out.open("x", encoding="utf8") as handle:
            json.dump(result, handle, ensure_ascii=True, indent=2, allow_nan=False)
            handle.write("\n")


if __name__ == "__main__":
    main()
