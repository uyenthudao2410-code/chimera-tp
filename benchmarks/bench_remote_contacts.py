"""Repeatable multi-touch tests on the disposable Android WebView only.

The instrument constructs native MotionEvents with changing pointer indices.
The page then sees WebView's own touch processing and sends real WS packets.
The receiver is an isolated RGB echo, never a remote input channel.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import time

from .bench_remote_android import geometry, timings
from .build_remote_android import sdk_directory
from .display_analysis import dist
from .remote_android_input import Emulator
from .remote_android_lab import serve
from .remote_touch_lab import commands

COUNTS = {"SCROLL_TWO": 2, "SCROLL_THREE": 3, "CANCEL_TWO": 2, "SPREAD": 2, "PINCH": 2, "DRAG": 1}


def verify_contacts(record):
    name = record["kind"]
    count = COUNTS[name]
    events = record["events"]
    touches = [e for e in events if e[1].startswith("touch")]
    if not touches or not all(e[2] is True and math.isfinite(e[0]) and math.isfinite(e[3])
                              and all(math.isfinite(v) for pt in e[4] for v in pt)
                              for e in touches):
        raise ValueError("missing WebView events or invalid touch data")
    if any(b[0] < a[0] or b[3] < a[3] for a, b in zip(touches, touches[1:])):
        raise ValueError("touch stream moved backwards")
    expected = list(range(1, count + 1))
    starts = [len(e[4]) for e in touches if e[1] == "touchstart"]
    ends = [len(e[4]) for e in touches if e[1] == "touchend"]
    cancelled = [e for e in touches if e[1] == "touchcancel"]
    if (starts != expected or touches[0][1] != "touchstart" or touches[-1][4]
            or any(len(e[4]) > count for e in touches)):
        raise ValueError("wrong contact count")
    if name == "CANCEL_TWO":
        if not cancelled or ends or touches[-1][1] != "touchcancel":
            raise ValueError("cancel did not reach the page")
    elif cancelled or ends != list(reversed(range(count))) or touches[-1][1] != "touchend":
        raise ValueError("wrong contact release order")
    held = [e for e in touches if len(e[4]) == count and e[1] == "touchmove"]
    if len(held) < 3 or record.get("key_actions") or record["state"]["dragging"]:
        raise ValueError("lost touch samples, unexpected input or stuck drag")
    packets = commands(events)
    view = record["state"]
    if not all(math.isfinite(view[k]) for k in ("width", "height", "scale", "x", "y")):
        raise ValueError("nonfinite viewport")
    duration = touches[-1][0] - touches[0][0]
    result = dict(contacts=count, moves=len(held), duration_ms=round(duration, 2),
                  packets=len(packets), end_zoom=round(view["scale"], 4))
    if name in ("SPREAD", "PINCH"):
        if packets or any(e[1] in ("ack", "receive") for e in record["response"]):
            raise ValueError("local zoom leaked a host command or drew an unexpected image")
        if name == "SPREAD":
            if not 1.9 <= view["scale"] <= 2.1:
                raise ValueError("wrong zoom after spreading")
            alone = [e for e in touches if e[1] == "touchmove" and len(e[4]) == 1]
            if not alone:
                raise ValueError("missed one-finger continuation after spreading")
            drift = view["x"] - (1 - view["scale"]) * view["width"]/2
            if abs(drift + 32) > 3:
                raise ValueError("surviving finger did not pan by 32 pixels")
            result["pan_css"] = round(drift, 2)
        elif abs(view["scale"] - 1) > .01 or max(abs(view["x"]), abs(view["y"])) > 1:
            raise ValueError("inward pinch did not restore fit")
        return result

    if abs(view["scale"] - 1) > .001:
        raise ValueError("unintended zoom")
    scale = max(1366 / view["width"], 768 / view["height"])
    acks, decode = timings(record)
    if not packets or not touches[0][0] <= packets[0][0] <= acks[0][0] <= acks[-1][0]:
        raise ValueError("missing or out-of-order gesture feedback")
    result.update(acknowledged=len(acks), decode_ms=dist(decode),
                  first_command_to_ack_ms=round(acks[0][0] - packets[0][0], 2))
    if name == "DRAG":
        button = [p[:3] for _, p in packets if p[0] != 1]
        first, last = packets[0][1], packets[-1][1]
        if (button != [(2, 0, 1), (2, 0, 0)] or first[:3] != button[0] or last[:3] != button[-1]
                or len(packets) < 3 or abs(first[4] - last[4]) > 1):
            raise ValueError("invalid or duplicate drag edge")
        travel = (last[3] - first[3]) / scale
        expected_distance = 64
    else:
        sign = 1 if name == "SCROLL_THREE" else -1
        if not all(p[:3] == (5, 0, 0) and p[3] * sign > 0 and
                   0 <= p[4] < 1366 and 0 <= p[5] < 768 for _, p in packets):
            raise ValueError("unintended click or invalid pixel scroll")
        travel = sum(p[3] for _, p in packets) / (16 * scale)
        expected_distance = 64 * sign
        if name == "CANCEL_TWO":
            # Cancellation can discard one coalesced move. It must never
            # create a fresh fling after the last delivered sample.
            first_y = next(e[4][0][1] for e in touches if len(e[4]) == count)
            expected_distance = held[-1][4][0][1] - first_y
            if packets[-1][0] > touches[-1][0] or expected_distance > -20:
                raise ValueError("cancel initiated more remote input or ended too early")
    if abs(travel - expected_distance) > 1.5:
        raise ValueError(f"unexpected travel {travel:.2f}, expected {expected_distance:.2f} CSS px")
    result.update(travel_css=round(travel, 3), error_css=round(travel - expected_distance, 3))
    return result


def exercise(device, fixture, rows):
    scores = {}
    for wide in (False, True):
        side = "landscape" if wide else "portrait"
        if wide:
            device.rotate(fixture, wide=True)
        time.sleep(.65)
        view = fixture.observe()
        geometry(view, wide=wide)
        scores[side] = {}
        for name in COUNTS:
            if name == "DRAG":
                device.tap_control(view, "btnCapScrollMode")
                time.sleep(.4)
                toggle = fixture.observe()
                if toggle["scroll"] != "false" or commands(toggle["events"]):
                    raise ValueError("could not enable direct drag")
            device.gesture(fixture, view, name)
            time.sleep(1.6)
            row = dict(fixture.observe(), kind=name, orientation=side)
            rows.append(row)
            scores[side][name] = verify_contacts(row)
            print(side, name, scores[side][name], flush=True)
            if name == "DRAG":
                device.tap_control(row, "btnCapScrollMode")
                time.sleep(.4)
                restored = fixture.observe()
                if commands(restored["events"]):
                    raise ValueError("unexpected input on mode restore")
                geometry(restored, wide=wide)
    return scores


def sources():
    base = Path(__file__).resolve().parent.parent
    names = ["benchmarks/" + name for name in (
        "bench_remote_contacts.py", "bench_remote_android.py", "remote_android_lab.py",
        "remote_android_input.py", "remote_touch_lab.py", "build_remote_android.py",
        "android_touch/AndroidManifest.xml", "android_touch/ChimeraTouchLab.java",
        "android_touch/GestureProbe.java", "android_touch/res/xml/loopback.xml",
    )]
    names.extend("chimera_tp/platform/" + name for name in
                 ("remote_mobile_ui.py", "remote_touch_ui.py", "remote_video_ui.py"))
    return {name: hashlib.sha256((base / name).read_bytes()).hexdigest() for name in names}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    device = Emulator(sdk_directory(args.sdk), args.serial, gestures=True)
    report = {
        "schema": "chimera.android.contacts.v1", "ok": False, "records": [], "sources": sources(),
        "at": datetime.now(timezone.utc).isoformat(),
        "scope": "Android emulator, in-app MotionEvent sequences, WebView and private WS RGB echo. "
                 "No physical touchscreen, GNOME or panel timing.",
    }
    args.out.parent.mkdir(exist_ok=True, parents=True)
    with args.out.open("x", encoding="utf-8", newline="\n") as stream:
        try:
            report.update(device.verify())
            with serve() as fixture, device.connect(fixture):
                report["summary"] = exercise(device, fixture, report["records"])
                report["received"] = fixture.inputs
                report["acknowledged"] = fixture.ack
            if sources() != report["sources"]:
                raise ValueError("fixture sources changed")
            report["ok"] = True
        except Exception as exc:
            report["error"] = type(exc).__name__ + " " + str(exc)[:200]
            raise
        finally:
            json.dump(report, stream, indent=2, allow_nan=False)
            stream.write("\n")


if __name__ == "__main__":
    main()
