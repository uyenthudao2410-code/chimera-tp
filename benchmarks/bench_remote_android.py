"""Test Android WebView touch on a fresh local emulator with the Lab APK installed.

The peer is an in-memory image echo on 127.0.0.1. Neither desktop input nor
a real remote session is involved. The report measures JavaScript event to
canvas acknowledgement. requestAnimationFrame is not physical presentation.
"""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import hashlib
import json
import math
from pathlib import Path
import time

from chimera_tp.platform.remote_mobile_ui import render_remote_html

from .build_remote_android import sdk_directory
from .display_analysis import dist
from .remote_android_ime import check_typing, test_keyboard as offline_keyboard
from .remote_android_input import Emulator
from .remote_android_lab import serve
from .remote_touch_lab import commands


def geometry(view, *, wide):
    w, h = view["width"], view["height"]
    box = view["state"]
    if not (w >= 300 and h >= 270 and (w > h) == wide and view["input"] == "touch"
            and view["scroll"] == "true" and view["viewport"][2] == 1
            and math.isclose(box["scale"], 1, abs_tol=.001)
            and box["width"] >= .75 * w and box["height"] >= .52 * h
            and 0 <= box["left"] < box["left"] + box["width"] <= w + 1
            and 0 <= box["top"] < box["top"] + box["height"] <= h + 1):
        raise ValueError("wrong orientation, geometry or first-use input mode")
    for name in ("btnCapScrollMode", "btnFloatZoom", "btnCapKey", "btnFloatMode"):
        button = view["controls"].get(name)
        if not button or min(button[2:4]) < 30 or not button[4]:
            raise ValueError("unreachable touch control " + name)
    return box["left"] + box["width"]/2, box["top"] + box["height"]/2


def timings(record):
    """Account for every frame, including coalesced animation callbacks."""
    events = record["response"]
    acks = [(e[0], e[2]) for e in events if e[1] == "ack"]
    receipts = [(e[0], e[2]) for e in events if e[1] == "receive"]
    if (not acks or len(acks) != len(receipts) or acks[-1][1] != record["frame"]
            or [n for _, n in acks] != list(range(acks[0][1], record["frame"] + 1))):
        raise ValueError("incomplete echo")
    elapsed = []
    for (a, seq), (b, seen) in zip(acks, receipts):
        if seq != seen or not (0 <= b <= a and math.isfinite(a)):
            raise ValueError("invalid echo order")
        elapsed.append(a - b)
    return acks, elapsed


def score_input(record):
    events = record["events"]
    touches = [e for e in events if e[1].startswith("touch")]
    if (len(touches) < 2 or touches[0][1] != "touchstart" or touches[-1][1] != "touchend"
            or not all(e[1] == "touchmove" for e in touches[1:-1])
            or not all(e[2] is True for e in touches)
            or not all(len(e[4]) == 1 for e in touches[:-1]) or touches[-1][4]):
        raise ValueError("expected a single trusted contact")
    packets = commands(events)
    acks, decode = timings(record)
    if not packets or not (touches[0][0] <= packets[0][0] <= acks[0][0] <= acks[-1][0]):
        raise ValueError("missing or early response")
    box = record["state"]
    scale = max(1366 / box["width"], 768 / box["height"]) / box["scale"]
    x, y = touches[0][4][0]
    expected_x = 683 + (x - box["left"] - box["width"]/2) * scale
    expected_y = 384 + (y - box["top"] - box["height"]/2) * scale
    if record["kind"] == "tap":
        _, p = packets[0]
        if not (len(packets) == len(acks) == 1 and p[:3] == (3, 0, 0)
                and abs(p[3] - expected_x) <= 3 and abs(p[4] - expected_y) <= 3
                and touches[-1][0] <= packets[0][0] <= acks[0][0]):
            raise ValueError("misplaced or duplicate tap")
        return {"x": p[3], "y": p[4], "release_to_ack_ms": round(acks[0][0] - touches[-1][0], 3),
                "command_to_ack_ms": round(acks[0][0] - packets[0][0], 3),
                "decode_ms": round(decode[0], 3)}
    direction = {"up": -1, "down": 1}[record["kind"]]
    if len(packets) < 3 or not all(p[:3] == (5, 0, 0) and direction * p[3] > 0
                                    and 0 <= p[4] < 1366 and 0 <= p[5] < 768 for _, p in packets):
        raise ValueError("lost, reversed or non-pixel scroll")
    samples = [t for t, _ in acks]
    last = touches[-1][0]
    drag = sum(p[3] for t, p in packets if t <= last) / (16 * scale)
    coast = sum(p[3] for t, p in packets if t > last) / (16 * scale)
    lifts = [e for e in record["response"] if e[1] == "lift"]
    if len(lifts) != 1 or abs(lifts[0][3] - x) > 1:
        raise ValueError("missing or off-axis lift")
    # A final contact or a coalesced packet can land after the touchend
    # listener. Subtract measured travel from *all* emitted pixel units.
    distance = lifts[0][4] - y
    if abs(distance - record["requested_css"]) > 1.5:
        raise ValueError("swipe endpoints do not match Android coordinates")
    inertia = drag + coast - distance
    frames = [e[2] for e in record["response"] if e[1] == "physics" and e[0] >= last]
    intervals = [b-a for a, b in zip(frames, frames[1:]) if b > a]
    duration = max(1, last - touches[0][0])
    return {
        "moves": len(touches) - 2, "packets": len(packets), "frames": len(acks),
        "requested_css": record["requested_css"], "drag_before_release_css": round(drag, 2),
        "after_release_css": round(coast, 2),
        "contact_css": round(distance, 2), "inertia_css": round(inertia, 2),
        "physics_gap_ms": dist(intervals) if intervals else None,
        "coast_ms": round(max(0, packets[-1][0] - last), 2),
        "first_move_to_ack_ms": round(samples[0] - touches[1][0], 3),
        "first_command_to_ack_ms": round(samples[0] - packets[0][0], 3),
        "frame_gap_ms": dist([b-a for a, b in zip(samples, samples[1:])]),
        "decode_ms": dist(decode), "contact_ms": round(duration, 2),
        "ack_hz_while_held": round(1000 * sum(t <= last for t in samples) / duration, 2),
    }


def exercise(device, lab, journal, *, taps, repeats=1):
    def sample(kind, **meta):
        row = dict(lab.observe(), kind=kind, **meta)
        journal.append(row)
        if kind not in ("tap", "up", "down") and commands(row["events"]):
            raise ValueError("unexpected remote control from toolbar")
        if kind != "ime" and row["key_actions"]:
            raise ValueError("unexpected remote typing")
        if lab.seq != lab.ack or lab.ack != row["frame"]:
            raise ValueError("incomplete response")
        return row

    scores = {}
    for wide in (False, True):
        if wide:
            device.rotate(lab, wide=True)
        time.sleep(.65)
        view = sample("landscape" if wide else "portrait")
        x, y = geometry(view, wide=wide)
        taps_ms, swipes = [], []
        for i in range(taps):
            device.tap(view, x + (-28 if i % 2 else 28), y)
            time.sleep(.22)
            taps_ms.append(score_input(sample("tap")))
        for name, dy in (("up", -96), ("down", 96)) * repeats:
            device.swipe(view, (x, y-dy/2), (x, y+dy/2), 440)
            time.sleep(1.6)
            swipes.append(score_input(sample(name, requested_css=dy)))
        left, top, width, height, _ = view["controls"]["tvContextBar"]
        device.swipe(view, (left + .8*width, top + height/2), (left + .2*width, top + height/2), 300)
        time.sleep(.4)
        moved = sample("toolbar")
        if moved["toolbarOffset"] - view["toolbarOffset"] < 2:
            raise ValueError("toolbar swipe was ignored")
        device.tap_control(view, "btnCapKey")
        time.sleep(.75)
        typing = sample("keyboard")
        if not typing["controls"].get("tvKeyInp") or not typing["controls"]["tvKeyInp"][4]:
            raise ValueError("keyboard field inaccessible")
        keyboard = check_typing(device, view, typing, sample) if lab.keyboard else None
        device.tap_control(typing, "btnTvDrawerClose")
        time.sleep(.7)
        restored = sample("restored")
        geometry(restored, wide=wide)
        if restored["controls"].get("tvKeyInp"):
            raise ValueError("keyboard did not close")
        if keyboard:
            for key in ("left", "top", "width", "height", "x", "y", "scale"):
                if not math.isclose(restored["state"][key], view["state"][key], abs_tol=.01 if key == "scale" else 1):
                    raise ValueError("keyboard changed the viewport after closing")
        scores[view["kind"]] = {
            "offline_ime": keyboard,
            "viewport": [view["width"], view["height"]], "dpr": view["dpr"],
            "keyboard_viewport": typing["viewport"],
            "keyboard_focus": typing["keyboardFocus"],
            "keyboard_resized": typing["viewport"][1] < view["viewport"][1] - 50,
            "release_to_ack_ms": dist([r["release_to_ack_ms"] for r in taps_ms]),
            "taps": taps_ms, "scrolls": swipes,
        }
    return scores


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--verify-ime", action="store_true",
                        help="temporarily enable the separate offline test keyboard on a lab emulator")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--taps", type=int, choices=range(2, 21), default=8)
    parser.add_argument("--repeats", type=int, choices=range(1, 9), default=1)
    args = parser.parse_args()
    device = Emulator(sdk_directory(args.sdk), args.serial)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    report = {"schema": "chimera.android.touch.v1", "ok": False, "records": [],
              "scope": "Android emulator, WebView, adb reverse, local image echo, no GNOME or scanout"}
    with args.out.open("x", encoding="utf-8", newline="\n") as out:
        try:
            report.update(device.verify())
            with (serve(keyboard=args.verify_ime) as lab, device.connect(lab),
                  offline_keyboard(device) if args.verify_ime else nullcontext()):
                report["source_sha256"] = hashlib.sha256(
                    render_remote_html(default_peer="fixture", peers=["fixture"])
                ).hexdigest()
                report["mode"] = "tile" if lab.tile else "tiles420"
                report["summary"] = exercise(device, lab, report["records"], taps=args.taps,
                                             repeats=args.repeats)
                report["received"] = lab.inputs
                report["acknowledged"] = lab.ack
            report["ok"] = True
        except Exception as exc:
            report["error"] = type(exc).__name__ + " " + str(exc)[:300]
            raise
        finally:
            json.dump(report, out, ensure_ascii=False, indent=2, allow_nan=False)
            out.write("\n")
    print("verified", report["mode"], report["received"], "commands", report["acknowledged"], "frames")
    for key, row in report["summary"].items():
        print(key, row["viewport"], row["release_to_ack_ms"], len(row["scrolls"]), "swipes",
              "IME verified" if row["offline_ime"] else "IME not tested")


if __name__ == "__main__":
    main()
