"""Measure trusted Android WebView gestures on an isolated synthetic GNOME display.

The only end-to-end clock is in the viewer. It starts at event dispatch and
ends when a verified GTK marker becomes readable in the decoded image. The
test uses ADB reverse and SSH TCP. It cannot measure physical panel latency.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import time

from .bench_display_pair import source_tree
from .bench_display_touch import touch_source
from .build_remote_android import sdk_directory
from .display_analysis import picture_quality
from .display_android import observe_android
from .display_android_score import center, summarize, verify
from .display_android_trace import describe
from .display_pointer import TAPS
from .display_transport import Channel, ROOT, stage
from .remote_android_input import Emulator
from .run_display_matrix import digest, wait_capacity, write_json


def sources():
    files = ["bench_display_android.py", "display_android.py", "display_android_score.py",
             "remote_android_input.py", "build_remote_android.py", "display_android_trace.py",
             "android_touch/ChimeraTouchLab.java", "android_touch/GestureProbe.java",
             "android_touch/AndroidManifest.xml",
             "android_touch/res/xml/loopback.xml"]
    return {**touch_source(), **{"benchmarks/" + p: digest(ROOT / "benchmarks" / p) for p in files}}


def exercise(device, channel, row):
    with observe_android(channel, device, wide=row["orientation"] == "landscape",
                         atlas=row["repairs"] == "atlas") as viewer:
        try:
            first = viewer.poll(image=True)
            view = viewer.view
            x, y = center(view, row["orientation"])
            start = channel.rx
            for i in range(TAPS):
                viewer.active()
                device.tap(view, x + (-32 if i % 2 else 32), y)
                viewer.wait_marker(0xa001 + i)
                time.sleep(.07)
            row["tap_bytes"] = channel.rx - start
            start = channel.rx
            viewer.active()
            device.swipe(view, (x, y+48), (x, y-48), 440)
            time.sleep(2.2)
            last = viewer.poll(image=True)
            row["swipe_bytes"] = channel.rx - start
            return first, last
        finally:
            row.update(view=viewer.view, observer=viewer.stats, errors=viewer.errors,
                       events=viewer.events, contacts=viewer.positions, packets=viewer.packets)


def trial(device, peer, archive, row):
    channel = Channel(peer, archive, "web", 60, 3, touch=True, guest_start="quiet",
                      trace=row.get("instrumented", False), standby=row.get("standby"))
    try:
        channel.start()
        first, last = exercise(device, channel, row)
    finally:
        channel.close()
        row.update(guest=channel.metadata, rx=channel.rx, tx=channel.tx,
                   exit_code=channel.proc.returncode if channel.proc else None,
                   admission=[s for s in channel.messages
                              if s.startswith(("admission", "capacity", "deferred"))])
    row["initial_quality"] = picture_quality(first, channel.reference)
    row["final_quality"] = picture_quality(last, channel.final_reference, full=True)
    row["result"] = verify(row)


def schedule(rounds, paired):
    for turn in range(1, rounds + 1):
        sides = ("portrait", "landscape")
        for side in sides if turn % 2 else reversed(sides):
            order = ("separate", "atlas") if paired else ("atlas",)
            if (turn + (side == "landscape")) % 2 == 0:
                order = tuple(reversed(order))
            for arm in order:
                yield turn, side, arm


def run(args):
    device = Emulator(sdk_directory(args.sdk), args.serial)
    system = device.verify()
    args.out.mkdir(parents=True, exist_ok=args.resume)
    manifest = args.out / "manifest.json"
    if args.resume and (not manifest.exists() or (args.out / "complete.json").exists()):
        raise ValueError("resume only interrupted runs")
    before = sources()
    identity = {}
    if args.standby:
        identity.update(standby=list(args.standby), tree_sha256=source_tree())
    wait_capacity(args.peer, args.admission_timeout)
    archive = stage(args.peer, native=args.native, codec=args.codec)
    meta = dict(schema="chimera.android.gnome.v3", paired=args.compare_repairs,
                instrumented=args.trace,
                scope="Emulated Android WebView, ADB reverse, SSH TCP, isolated GTK 1366x768, "
                      "4 ms marker polling. Android dispatch to decoded marker. No scanout or physical phone.",
                bundle_sha256=Path(archive).stem, peer=args.peer, sources=before,
                rounds=args.rounds, taps=TAPS, system=system, **identity)
    if args.resume:
        if json.loads(manifest.read_bytes()) != meta:
            raise ValueError("Android measurement sources or environment changed")
    else:
        write_json(manifest, meta)
    rows = []
    for turn, side, arm in schedule(args.rounds, args.compare_repairs):
        prefix = f"{turn:03d}-{side}-{arm}"
        prior = sorted(args.out.glob(prefix + "-*.json"))
        records = [json.loads(path.read_bytes()) for path in prior]
        if records and (any(r["ok"] for r in records[:-1]) or not args.resume):
            raise ValueError("unexpected duplicate trial")
        if records and records[-1]["ok"]:
            row = records[-1]
            if (row["orientation"] != side or row["turn"] != turn or row["repairs"] != arm
                    or row["result"] != verify(row)
                    or any(row.get(k) != meta.get(k) for k in ("standby", "tree_sha256"))
                    or row["bundle_sha256"] != meta["bundle_sha256"]):
                raise ValueError("inconsistent Android trial")
        else:
            status = wait_capacity(args.peer, args.admission_timeout)
            if sources() != before:
                raise RuntimeError("measurement sources changed")
            row = dict(arm="android", turn=turn, orientation=side, repairs=arm, ok=False,
                       instrumented=args.trace, at=datetime.now(timezone.utc).isoformat(), capacity=status,
                       bundle_sha256=meta["bundle_sha256"], **identity)
            print("starting", prefix, status, flush=True)
            try:
                trial(device, args.peer, archive, row)
                if sources() != before:
                    raise RuntimeError("measurement sources changed")
                row["ok"] = True
            except Exception as exc:
                row["failure"] = f"{type(exc).__name__}: {str(exc)[:200]}"
                raise
            finally:
                write_json(args.out / f"{prefix}-{len(prior)+1:02d}.json", row)
        rows.append(row)
        print(prefix, row["result"]["commands"], "commands", row["result"]["fps"], "fps", flush=True)
    raw = {p.name: digest(p) for p in sorted(args.out.glob("[0-9]*.json"))}
    fields = ("at", "turn", "orientation", "repairs", "view", "initial_quality", "final_quality",
              "rx", "tx", "tap_bytes", "swipe_bytes", "result")
    if args.compare_repairs:
        summary = {arm: summarize([r for r in rows if r["repairs"] == arm]) for arm in ("separate", "atlas")}
    else:
        summary = summarize(rows)
    phases = {mode: describe([r for r in rows if r["repairs"] == mode])
              for mode in sorted({r["repairs"] for r in rows})}
    report = dict(**meta, valid=len(rows), failed=len(raw)-len(rows), stages=phases,
                  raw_sha256=raw, summary=summary,
                  trials=[{k: row[k] for k in fields} for row in rows])
    write_json(args.out / "complete.json", report)
    print(json.dumps(report["summary"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--peer", default="svhome")
    parser.add_argument("--native", type=Path, required=True)
    parser.add_argument("--codec", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--standby", nargs=2, metavar=("EPOCH", "RECEIPT"),
                        help="verify and run the specified precompiled installation")
    parser.add_argument("--admission-timeout", type=int, default=900)
    parser.add_argument("--rounds", type=int, choices=range(1, 6), default=2)
    parser.add_argument("--trace", action="store_true",
                        help="diagnose guest stages separately from normal timing runs")
    parser.add_argument("--compare-repairs", action="store_true",
                        help="counterbalance separate and packed PNGs on the same build")
    parser.add_argument("--resume", action="store_true")
    run(parser.parse_args())


if __name__ == "__main__":
    main()
