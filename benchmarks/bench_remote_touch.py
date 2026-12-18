"""Counterbalanced touch A/B in Chrome against a loopback WebSocket receiver.

Use --baseline-html with a previously frozen render_remote_html() document
for the same fixture peer. The host never receives input. CSS clocks end at
the JS call to WebSocket.send or the cursor style update, not at scan-out.
"""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path
import sys

from chimera_tp.platform.remote_mobile_ui import render_remote_html
from .remote_touch_lab import LANDSCAPE, PORTRAIT, commands, replay_scroll, touch_page


SIZES = {"portrait": PORTRAIT, "landscape": LANDSCAPE}


def stats(values):
    values = sorted(v for v in values if v is not None)

    def pct(q):
        return round(values[math.ceil(q * len(values)) - 1], 3) if values else None

    return {"n": len(values), "p50": pct(.5), "p95": pct(.95), "max": pct(1)}


def first_after(events, kind, minimum):
    return next((t for t, k, *_ in events if k == kind and t >= minimum), None)


def gesture(s, name, direction):
    """Include missed gestures and count both absent and unwanted packets."""
    s.reset()
    if name == "swipe":
        s.two("start")
        for i in range(1, 5):
            s.two("move", direction * 13 * i)
            s.wait(18)
        s.wait(130)
        s.dispatch("end")
        s.wait(360)
    elif name == "drag":
        s.dispatch("start", (0, 0))
        for i in range(1, 6):
            s.dispatch("move", (i * 11 * direction, 0))
        s.dispatch("end")
        s.wait(85)
    elif name == "tap":
        s.tap()
        s.wait(55)
        s.tap(44, 0)
        s.wait(70)
    else:
        raise ValueError("unknown gesture")

    events = s.verified_events()
    if any(not args[0] for _, k, *args in events if k.startswith("touch")):
        raise ValueError("unexpected untrusted event")
    tx = commands(events)
    moves = [(event[0], event[3]) for event in events if event[1] == "touchmove"]
    up = first_after(events, "touchend", 0)
    first = next((t for t, p in tx if p[0] == (4 if name == "swipe" else 1)), None)
    row = {
        "action": name, "moves": len(moves), "packets": len(tx),
        "first_step": False, "first_send_ms": None, "event_to_send_ms": None,
        "cursor_style_ms": None, "stale_scroll": 0, "stale_moves": 0,
        "extra_clicks": 0, "targeted": None, "distance": None,
    }
    if name == "tap":
        clicks = [p for _, p in tx if p[0] == 3]
        row["clicks"] = sum(1 + p[2] for p in clicks)
        row["extra_clicks"] = max(0, row["clicks"] - 2)
        row["correct"] = [p[:3] for p in clicks] == [(3, 0, 0), (3, 0, 0)] and len(tx) == 2
        return row
    if first is not None and moves:
        row["first_send_ms"] = round(first - moves[0][0], 3)
        row["event_to_send_ms"] = round(first - moves[0][1], 3)
        row["first_step"] = moves[0][0] <= first < (moves[1][0] if len(moves) > 1 else up or first)
    if name == "swipe":
        row["stale_scroll"] = sum(p[0] == 4 and up is not None and t >= up for t, p in tx)
        row["distance"] = sum(abs(p[2]) for t, p in tx if p[0] == 4 and up is not None and t < up)
        row["targeted"] = bool(tx) and all(p[0] == 4 and 0 <= p[3] < 1366 and 0 <= p[4] < 768
                                           and p[3:] == tx[0][1][3:] for _, p in tx)
        row["correct"] = (
            len(moves) == 4 and up is not None and row["first_step"] and row["targeted"]
            and not row["stale_scroll"]
            and all(p[0] == 4 and p[1] == 0 and p[2] * direction > 0 and p[2] % 120 for _, p in tx)
        )
    else:
        buttons = [(t, p) for t, p in tx if p[0] == 2]
        if moves:
            cursor = first_after(events, "cursor", moves[0][0])
            if cursor is not None:
                row["cursor_style_ms"] = round(cursor - moves[0][0], 3)
        if len(buttons) == 2:
            row["stale_moves"] = sum(p[0] == 1 and t > buttons[-1][0] for t, p in tx)
            row["distance"] = (buttons[-1][1][3] - buttons[0][1][3]) * direction
        row["correct"] = bool(
            up is not None and moves and row["first_step"] and row["distance"] and row["distance"] > 0
            and [p[:3] for _, p in buttons] == [(2, 0, 1), (2, 0, 0)]
            and tx[-1][1][0] == 2 and all(p[0] in (1, 2) for _, p in tx)
        )
    return row


def trial(html, label, size, turn, repeats):
    with touch_page(html=html, mode="touch", size=SIZES[size], capsule=True) as s:
        center = s.page.evaluate(
            "([x,y]) => !!document.elementFromPoint(x,y)?.closest('#tvZoomLayer')", [s.x, s.y],
        )
        # Measure accessibility at the center separately. In landscape the
        # old navigation covers the midpoint and a tap would exit Live. Use
        # the same unobstructed upper quarter on both builds for timing.
        if size == "landscape":
            box = s.visual()
            s.y = round(box["top"] + box["height"] * .26)
        reachable = s.page.evaluate(
            "([x,y]) => [-36,0,36,44].every(dx => !!document.elementFromPoint(x+dx,y)?.closest('#tvZoomLayer'))",
            [s.x, s.y],
        )
        if not reachable:
            raise ValueError(f"timing region obstructed at {s.x},{s.y}")
        rows = []
        for action in ("swipe", "drag", "tap"):
            for repeat in range(repeats):
                row = gesture(s, action, 1 if (repeat + turn) % 2 else -1)
                rows.append(row)
                if action == "swipe":
                    # Stop baseline momentum after the fixed observation window.
                    # Drain the stop action separately so it cannot pass as input.
                    s.dispatch("start", (0, 0))
                    s.dispatch("cancel")
                    s.wait(75)
                    s.reset()
        return {
            "turn": turn, "document": label, "orientation": size, "center_reachable": center,
            "origin": [s.x, s.y], "chrome": s.page.context.browser.version, "rows": rows,
        }


def summarize(trials):
    actions = [r for t in trials for r in t["rows"]]
    swipes = [r for r in actions if r["action"] == "swipe"]
    drags = [r for r in actions if r["action"] == "drag"]
    return {
        "center_reachable": sum(t["center_reachable"] for t in trials),
        "trials": len(trials),
        "attempts": dict(Counter(r["action"] for r in actions)),
        "correct": dict(Counter(r["action"] for r in actions if r["correct"])),
        "verified_packets": sum(r["packets"] for r in actions),
        "first_scroll_at_first_move": sum(r["first_step"] for r in swipes),
        "scrolls_addressed": sum(r["targeted"] for r in swipes),
        "scrolls_after_lift": sum(r["stale_scroll"] for r in swipes),
        "moves_after_release": sum(r["stale_moves"] for r in drags),
        "extra_clicks": sum(r["extra_clicks"] for r in actions),
        "touchmove_to_scroll_send_ms": stats(r["first_send_ms"] for r in swipes),
        "event_stamp_to_scroll_send_ms": stats(r["event_to_send_ms"] for r in swipes),
        "touchmove_to_drag_send_ms": stats(r["first_send_ms"] for r in drags),
        "touchmove_to_cursor_style_ms": stats(r["cursor_style_ms"] for r in drags),
    }


def benchmark(baseline, rounds, repeats):
    if rounds not in (2, 4, 6, 8) or not 1 <= repeats <= 10:
        raise ValueError("use 2-8 even rounds and 1-10 repetitions")
    documents = {"candidate": render_remote_html(default_peer="fixture", peers=["fixture"])}
    if baseline:
        documents["baseline"] = baseline.read_bytes()
        if documents["baseline"] == documents["candidate"]:
            raise ValueError("identical baseline")
    trials = []
    for turn in range(rounds):
        for size in SIZES:
            for label in list(documents)[::1 if turn % 2 else -1]:
                result = trial(documents[label], label, size, turn + 1, repeats)
                trials.append(result)
                print(turn + 1, label, size, sum(r["correct"] for r in result["rows"]), flush=True)
    versions = {t["chrome"] for t in trials}
    if len(versions) != 1:
        raise ValueError("browser version changed")
    replay = {}
    for key, size in SIZES.items():
        with touch_page(html=documents["candidate"], mode="touch", size=size) as s:
            replay[key] = [replay_scroll(s, hz) for hz in (60, 90, 120)]
    return {
        "schema": "chimera.remote-touch.v1",
        "scope": "Trusted Chrome CDP, synthetic 1366x768 image, private local WS. No OS commands.",
        "timing": "First JS touchmove capture to first WebSocket.send. Missing sends excluded from time only.",
        "replay_scope": "Scripted 90 CSS px over 200 ms. Virtual rAF and sample clock, no physical phone.",
        "stop": "Finger stationary >=130 ms before lift, 360 ms after lift.",
        "chrome": versions.pop(), "rounds": rounds, "repeats": repeats,
        "documents_sha256": {k: sha256(v).hexdigest() for k, v in documents.items()},
        "harness_sha256": {p.name: sha256(p.read_bytes()).hexdigest() for p in (
            Path(__file__), Path(__file__).with_name("remote_touch_lab.py"),
            Path(__file__).with_name("remote_video_lab.py"),
        )},
        "origin_y": "50% of stage in portrait, 26% in landscape on both, center separately hit tested",
        "sizes": SIZES, "candidate_replay": replay,
        "summary": {
            label: {key: summarize([t for t in trials if t["document"] == label and t["orientation"] == key])
                    for key in SIZES}
            for label in documents
        },
        "trials": trials,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-html", type=Path)
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("choose a new report path")
    report = benchmark(args.baseline_html, args.rounds, args.repeats)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write("\n")
    for key, result in report["summary"]["candidate"].items():
        print(key, result)
    return int(any(r["attempts"] != r["correct"] for r in report["summary"]["candidate"].values()))


if __name__ == "__main__":
    sys.exit(main())
