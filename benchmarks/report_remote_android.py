"""Verify local Android touch trials from raw browser and receiver records.

Recompute the distances, composition events, frame acknowledgements and RGB
markers. This tool never opens the emulator or a network connection.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re

from chimera_tp.omega_spine.release_conductor import _compute_tree_manifest
from chimera_tp.platform.remote_mobile_ui import render_remote_html

from .bench_remote_android import geometry, score_input
from .bench_remote_contacts import COUNTS, sources, verify_contacts
from .display_analysis import dist
from .remote_android_ime import keyboard_action, keyboard_bounds
from .remote_touch_lab import commands
from .run_display_matrix import digest, write_json

SIDES = ("portrait", "landscape")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_receipts(data, *, includes_start):
    # The contact fixture consumes the opening frame before recording the
    # first gesture. The single-finger test records that frame in its first row.
    previous = 0 if includes_start else 1
    total = 0
    merged = []
    last_clock = 0
    require(data["records"] and all(type(data[k]) is int for k in ("received", "acknowledged")),
            "empty records or invalid receiver counters")
    for i, row in enumerate(data["records"]):
        require(not (row["errors"] or row["failures"] or row["dropped"]), "unhealthy viewer")
        keys = len(row["key_actions"])
        require(keys == sum(e[1] == "keyboard" for e in row["response"]), "keyboard count")
        packet_times = [t for t, _ in commands(row["events"])]
        key_times = [e[0] for e in row["response"] if e[1] == "keyboard"]
        times = sorted(packet_times + key_times)
        require(all(type(t) in (int, float) and math.isfinite(t) and t >= last_clock for t in times)
                and packet_times == sorted(packet_times) and key_times == sorted(key_times),
                "invalid command clock")
        sent = len(times)
        total += sent
        expected = [total % 256, 180, 117] if total else [18, 31, 58]
        require(row["rgb"] == expected and all(type(x) is int for x in row["rgb"]),
                "final patch does not match the accepted command count")
        end = row["frame"]
        require(type(end) is int and previous <= end <= previous + sent + int(previous == 0),
                "frame count outside command bounds")
        opening = int(previous == 0)
        require(end >= previous + opening + int(bool(sent)), "no response to input")
        target = list(range(previous + 1, end + 1))
        outstanding = {}
        received, acknowledged = [], []
        last_receipt = None
        for event in row["response"]:
            stamp, kind = event[:2]
            if kind not in ("receive", "ack"):
                continue
            require(len(event) == 3 and type(event[2]) is int, "invalid frame sequence")
            seq = event[2]
            require(type(stamp) in (int, float) and math.isfinite(stamp) and stamp >= last_clock,
                    "invalid frame clock")
            last_clock = stamp
            if kind == "receive":
                index = len(received) - opening
                if index >= 0:
                    require(index < sent and times[index] <= stamp, "frame precedes input")
                require(seq not in outstanding and len(outstanding) < 2, "credit window exceeded")
                last_receipt = stamp
                received.append(seq)
                outstanding[seq] = stamp
            else:
                require(seq in outstanding and outstanding.pop(seq) <= stamp, "early acknowledgement")
                acknowledged.append(seq)
        require(not outstanding and received == acknowledged == target, "missing frame or ACK")
        require(not times or (last_receipt is not None and times[-1] <= last_receipt),
                "last command arrived after the final frame")
        frames = end - previous - opening
        if sent > frames:
            merged.append({"record": i, "commands": sent, "echoes": frames})
        previous = end
    require(total == data["received"] and previous == data["acknowledged"], "receiver totals")
    return merged


def score_single(rows, side):
    require(len(rows) >= 13 and rows[0]["kind"] == side, "missing Android viewport")
    view = rows[0]
    geometry(view, wide=side == "landscape")
    taps = [r for r in rows if r["kind"] == "tap"]
    swipes = [r for r in rows if r["kind"] in ("up", "down")]
    require(2 <= len(taps) <= 20 and 2 <= len(swipes) <= 16 and not len(swipes) % 2, "trial size")
    expected = ([side] + ["tap"] * len(taps) + ["up", "down"] * (len(swipes) // 2)
                + ["toolbar", "keyboard"] + ["ime"] * 5 + ["restored"])
    require([r["kind"] for r in rows] == expected, "contact order")
    for r in rows:
        if r["kind"] != "ime":
            require(not r["key_actions"], "unexpected typing")
        if r["kind"] not in ("tap", "up", "down"):
            require(not commands(r["events"]), "unexpected remote gesture")
    toolbar, typing, *edits, restored = rows[-8:]
    require(toolbar["toolbarOffset"] - view["toolbarOffset"] >= 2, "unresponsive toolbar")
    require(typing["keyboardFocus"] and typing["controls"]["tvKeyInp"][4], "keyboard not focused")
    ime = keyboard_bounds(view, typing)
    actions = []
    for i, r in enumerate(edits):
        require(r["key_index"] == i and r["keyboardFocus"], "missing IME action or focus")
        actions.append(keyboard_action(r, i))
    ime["actions"] = actions
    geometry(restored, wide=side == "landscape")
    require(not restored["controls"].get("tvKeyInp"), "keyboard still visible")
    for field in ("left", "top", "width", "height", "x", "y", "scale"):
        require(math.isclose(restored["state"][field], view["state"][field],
                             abs_tol=.01 if field == "scale" else 1), "viewport changed on keyboard close")
    tap_scores = [score_input(r) for r in taps]
    return {
        "offline_ime": ime,
        "viewport": [view["width"], view["height"]], "dpr": view["dpr"],
        "keyboard_viewport": typing["viewport"], "keyboard_focus": typing["keyboardFocus"],
        "keyboard_resized": typing["viewport"][1] < view["viewport"][1] - 50,
        "release_to_ack_ms": dist([r["release_to_ack_ms"] for r in tap_scores]),
        "taps": tap_scores, "scrolls": [score_input(r) for r in swipes],
    }


def report(touch_path, gestures_path):
    touch, gestures = (json.loads(path.read_bytes()) for path in (touch_path, gestures_path))
    require(touch.get("ok") is True and gestures.get("ok") is True, "incomplete trials")
    require(touch["schema"] == "chimera.android.touch.v1"
            and gestures["schema"] == "chimera.android.contacts.v1", "schema mismatch")
    require(gestures["sources"] == sources(), "gesture sources changed")
    html = render_remote_html(default_peer="fixture", peers=["fixture"])
    require(touch["source_sha256"] == hashlib.sha256(html).hexdigest(), "viewer changed")
    require(all(touch[k] == gestures[k] for k in ("android", "wm_size", "wm_density")),
            "different Android environment")
    agents = {r["agent"] for data in (touch, gestures) for r in data["records"]}
    require(len(agents) == 1, "inconsistent browser")
    agent = next(iter(agents))
    engine = re.search(r"Chrome/([0-9.]+)", agent)
    require(engine and "; wv)" in agent, "unverified WebView")
    expected = [(side, name) for side in SIDES for name in COUNTS]
    require([(r["orientation"], r["kind"]) for r in gestures["records"]] == expected,
            "missing, repeated or reordered gesture")
    contacts = {side: {} for side in SIDES}
    for r in gestures["records"]:
        require(not r["key_actions"], "unexpected gesture key")
        contacts[r["orientation"]][r["kind"]] = verify_contacts(r)
    require(contacts == gestures["summary"], "contact score mismatch")
    rows = touch["records"]
    pivot = [r["kind"] for r in rows].index("landscape")
    single = {side: score_single(group, side)
              for side, group in zip(SIDES, (rows[:pivot], rows[pivot:]), strict=True)}
    require(single == touch["summary"], "touch score mismatch")
    measurements = [
        {"orientation": side, "run": i, "inertia": abs(r["inertia_css"]),
         "error_css": round(r["contact_css"] - r["requested_css"], 3),
         "direction_correct": r["requested_css"] * r["inertia_css"] > 0}
        for side in SIDES for i, r in enumerate(single[side]["scrolls"], 1)
    ]
    tree = _compute_tree_manifest(Path(__file__).resolve().parents[1] / "chimera_tp")[0]

    def compact(data, includes_start):
        keep = {k: data[k] for k in ("schema", "mode", "at", "scope", "source_sha256", "summary",
                                     "received", "acknowledged") if k in data}
        return dict(**keep, echo_coalescing=verify_receipts(data, includes_start=includes_start))

    return {
        "schema": "chimera.android.contacts-and-typing.v2",
        "tree_sha256": tree, "android": touch["android"], "emulated": True,
        "screen": touch["wm_size"], "density": touch["wm_density"], "engine": "WebView " + engine[1],
        "sources": sources(), "raw_sha256": {p.name: digest(p) for p in (touch_path, gestures_path)},
        "gestures": compact(gestures, False), "touch": compact(touch, True), "inertia_css": measurements,
        "scope": "Android emulator, synthetic RGB echo. Each response is verified against the receiver "
                 "and the final displayed marker. ACKs include the opening frame. No physical phone, "
                 "remote host or panel scanout. Inertia is total commanded displacement minus measured "
                 "contact travel. A signed direction check is recorded separately.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("touch", type=Path)
    parser.add_argument("gestures", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data = report(args.touch, args.gestures)
    write_json(args.out, data)
    print(data["engine"], "swipes", len(data["inertia_css"]), "per-contact metrics verified")


if __name__ == "__main__":
    main()
