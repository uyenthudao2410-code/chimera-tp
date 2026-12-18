"""Measure sustained trusted scrolling on the private GTK display.

One or two contacts travel a fixed distance. Dispatch does not wait for a video
response. The guest redraws a marker for its latest event number. A compositor
may combine many changes into one frame. Keep both counts and assign per-input
latency only when the ordered command and guest event counts match.
"""
from __future__ import annotations

import math
import time
from urllib.parse import parse_qs

from .bench_display_pair import observe, wait_frame
from .display_analysis import dist


STEPS = 48
SPAN = 144
HZ = 60
HOLD_MS = 180
MARKER = 0xa400
WHEEL_COMMANDS = 47
WHEEL_GAP_MS = 19
WHEEL_TARGETS = {"portrait": (683, 645), "landscape": (684, 552)}
WHEEL_SCHEMA = "chimera.mobile-wheel.v1"


def swipe_steps(contacts):
    """Fix the protocol before capture. Retain the original two-contact replay."""
    if type(contacts) is not int or contacts not in (1, 2):
        raise ValueError("expected one or two contacts")
    return WHEEL_COMMANDS if contacts == 1 else STEPS


def exercise(client, row):
    """Use real Chrome input dispatch scoped to the private exercise page."""
    contacts = row.get("web_contacts", 2)
    steps = swipe_steps(contacts)
    offsets = (0,) if contacts == 1 else (-36, 36)
    client.start()
    wait_frame(client, 0xa000, 0, 15)
    observe(client, .45)
    query = parse_qs(next(e[2] for e in client.events if e[1] == "start").lstrip("?"))
    if (query.get("tiles420") == ["1"]) != (row["arm"] == "tiles420"):
        raise ValueError("configuration mismatch")
    if ("chroma444" in query or any(query.get(k) != ["1"] for k in
                                   ("copyrect", "columns", "adaptive", "switch", "axis"))):
        raise ValueError("swipe requires the mobile socket")
    page = client.page
    cdp = page.context.new_cdp_session(page)
    cx, cy = page.evaluate("""() => {
      const r = document.getElementById('tvStage').getBoundingClientRect();
      const x = Math.round(r.left + r.width / 2), y = Math.round(r.top + r.height / 2);
      for (const dx of [-36, 0, 36]) {
        for (const dy of [-72, 0, 72]) {
          if (!document.elementFromPoint(x+dx, y+dy)?.closest('#tvZoomLayer'))
            throw Error('swipe surface is obstructed');
        }
      }
      return [x, y];
    }""")
    row["origin"] = [cx, cy]

    def dispatch(kind, offset=None):
        if not client.channel.touch or client.channel.proc.poll() is not None:
            raise RuntimeError("private touch channel stopped")
        points = [] if offset is None else [
            {"x": cx + dx, "y": cy + offset, "id": n}
            for n, dx in enumerate(offsets, 1)
        ]
        cdp.send("Input.dispatchTouchEvent", {"type": "touch" + kind, "touchPoints": points})

    first = client.snapshot()
    before = client.channel.rx
    dispatch("Start", SPAN // 2)
    sent = time.perf_counter()
    for i in range(1, steps + 1):
        # Do not burst to catch up after a slow dispatch. We report the
        # observed cadence rather than treating the request rate as achieved.
        gap = sent + 1 / HZ - time.perf_counter()
        if gap > 0:
            time.sleep(gap)
        sent = time.perf_counter()
        dispatch("Move", SPAN // 2 - i * SPAN // steps)
    page.wait_for_timeout(HOLD_MS)
    dispatch("End")
    observe(client, 1.2)
    row["scroll_down_bytes"] = client.channel.rx - before
    return first, client.snapshot()


def exercise_wheel(client, row):
    """Run one fixed RDP wheel sequence with the viewer polling throughout."""
    client.start()
    wait_frame(client, 0xa000, 0, 16)
    observe(client, .45)
    first = client.snapshot()
    before = client.channel.rx
    client.pointer(row["orientation"], wheel=True)
    deadline = time.monotonic() + 4
    while sum(e[1] == "pointer" for e in client.events) < WHEEL_COMMANDS:
        if time.monotonic() >= deadline:
            raise TimeoutError("RDP wheel sequence did not finish")
        observe(client, .006)
    observe(client, 1.2 + HOLD_MS / 1000)
    row["scroll_down_bytes"] = client.channel.rx - before
    return first, client.snapshot()


def _intervals(rows):
    return [round(b[0]-a[0], 3) for a, b in zip(rows, rows[1:])]


def scroll_format(events, *, unit=0, require_motion=True):
    """Validate the wire format and the exact order of its side-band records."""
    starts = [i for i, event in enumerate(events) if event[1] == "start"]
    formats = [i for i, event in enumerate(events) if event[1] == "axis-format"]
    units = [i for i, event in enumerate(events) if event[1] == "axis-unit"]
    motion = [i for i, event in enumerate(events) if event[1] == "pointer"
              and len(event) > 2 and event[2] in (4, 5)]
    start = events[starts[0]] if starts else []
    # The native Microsoft control has no WebSocket query.
    query = start[2] if len(start) == 3 and isinstance(start[2], str) else ""
    offered = parse_qs(query.lstrip("?"), keep_blank_values=True).get("axis")
    if offered is None:
        if formats or units or any(events[i][2] != 4 for i in motion):
            raise ValueError("unnegotiated pixel scroll")
        return 4
    first = next((i for i, event in enumerate(events) if event[1] == "frame"), None)
    if (offered != ["1"] or starts != [0] or len(formats) != 1 or first is None
            or not 0 < formats[0] < first or events[formats[0]][2:] != [1, 1]
            or not 0 <= start[0] <= events[formats[0]][0] <= events[first][0]
            or (require_motion and not motion) or units != [i + 1 for i in motion]):
        raise ValueError("missing or late pixel scroll negotiation")
    for i in motion:
        packet, record = events[i], events[i + 1]
        if (i <= first or len(packet) != 6 or packet[2] != 5 or type(packet[5]) is not int
                or not 0 < abs(packet[5]) <= 2880 or record[2:] != [unit]
                or not math.isfinite(record[0]) or not events[first][0] <= packet[0] <= record[0]
                or (i + 2 < len(events) and record[0] > events[i + 2][0])):
            raise ValueError("unexpected scroll source, units or magnitude")
    return 5


def score(events, received, *, wheel=None, contacts=2):
    steps = swipe_steps(contacts)
    moves = [e for e in events if e[1] == "touchmove"]
    commands = [e for e in events if e[1] == "pointer"]
    frames = [e for e in events if e[1] == "frame"]
    lift = [e for e in events if e[1] == "touchend" and e[2] == 0]
    starts = [e for e in events if e[1] == "touchstart" and e[2] == contacts]
    if wheel is not None:
        target = WHEEL_TARGETS.get(wheel)
        if (not target or len(commands) != WHEEL_COMMANDS
                or any(e[1].startswith("touch") for e in events)
                or any(command[2:] != [4, *target, -120] for command in commands)
                or any(gap < 10 for gap in _intervals(commands))):
            raise ValueError("invalid fixed RDP wheel sequence")
        moves = commands
    elif (not 2 <= len(moves) <= steps or len(starts) != 1 or len(lift) != 1
            or any(e[1] == "touchcancel" for e in events) or any(e[2] != contacts for e in moves)
            or (contacts == 1 and any(e[1] == "touchstart" and e[2] != 1
                                      or e[1] == "touchend" and e[2] != 0 for e in events))):
        raise ValueError("expected one uninterrupted swipe with the scheduled contacts")
    if (len(frames) < 3 or frames[0][2] != 0xa000 or any(e[3:5] != [1366, 768] for e in frames)
            or not 2 <= len(commands) <= 512 or not 2 <= len(received) <= 512):
        raise ValueError("incomplete swipe or incorrect display dimensions")
    if any(not math.isfinite(e[0]) or e[0] < 0 for e in events):
        raise ValueError("invalid client clock")
    if wheel is None and (not frames[0][0] <= starts[0][0] <= moves[0][0]
                          or moves[-1][0] > lift[0][0] - 72 or commands[-1][0] > lift[0][0]):
        raise ValueError("invalid contact or lift timestamp")
    if (not frames[0][0] <= moves[0][0] <= commands[0][0] <= frames[1][0]
            or commands[-1][0] > frames[-1][0]):
        raise ValueError("invalid swipe timeline, fling or late command")
    if any(b[0] < a[0] for a, b in zip(events, events[1:])):
        raise ValueError("client samples changed order")
    tag = scroll_format(events)
    if wheel is not None and tag != 4:
        raise ValueError("pixel input cannot be counted as a wheel train")
    limit = 2880 if tag == 5 else 276
    if any(e[2] != tag or e[3:5] != commands[0][3:5] or not -limit <= e[5] < 0
           or (wheel is None and tag == 4 and e[5] % 120 == 0) for e in commands):
        raise ValueError("unexpected action, discrete wheel or moving scroll origin")
    if not 0 <= commands[0][3] < 1366 or not 0 <= commands[0][4] < 768:
        raise ValueError("off-screen scroll target")
    for i, event in enumerate(received, 1):
        if (event[:2] != ["scroll-down", i] or not all(math.isfinite(x) for x in event[2:])
                or abs(event[2] - commands[0][3]) > 2 or abs(event[3] - commands[0][4]) > 2
                or (i > 1 and received[i-2][-1] >= event[-1])):
            raise ValueError("unexpected GTK order, action or position")
    sequence = [e[2] - MARKER for e in frames[1:]]
    if (sequence[0] < 1 or sequence[-1] != len(received)
            or any(b <= a for a, b in zip(sequence, sequence[1:]))):
        raise ValueError("stale, non-monotonic or incomplete final marker")
    motion = frames[1:]
    elapsed = motion[-1][0] - motion[0][0]
    move_time = moves[-1][0] - moves[0][0]
    if min(elapsed, move_time) <= 0:
        raise ValueError("zero duration swipe")

    # A skipped drawing does not imply a lost input. Record how long a
    # command is outstanding until the first marker at or beyond its number.
    visible_ms = []
    if len(commands) == len(received):
        done = 0
        for number, frame in zip(sequence, motion, strict=True):
            for command in commands[done:number]:
                if frame[0] < command[0]:
                    raise ValueError("image appeared before its command")
                visible_ms.append(round(frame[0] - command[0], 3))
            done = number
    return {
        "open_ms": round(frames[0][0], 2),
        "moves": len(moves), "commands": len(commands), "gtk": len(received), "markers": len(motion),
        "scroll_units": sum(-p[5] for p in commands),
        **({"unit": "1/16 remote pixel"} if tag == 5 else {}),
        "event_rate": round(1000 * (len(moves)-1) / move_time, 2),
        "marker_fps": round(1000 * (len(motion)-1) / elapsed, 2),
        "first_move_to_image_ms": round(motion[0][0] - moves[0][0], 2),
        "last_move_to_image_ms": round(motion[-1][0] - moves[-1][0], 2),
        "frame_gaps_ms": _intervals(motion),
        "input_gaps_ms": _intervals(moves),
        "command_to_image_ms": visible_ms,
        "markers_seen": sequence,
    }


def compare_wheel(rows):
    """Compare dispatch-to-image times, not the native device units.

    A wheel notch and a mobile axis increment both advance the test window
    one step. Report differences in delivered events rather than discarding
    a trial when the compositor or control combines commands.
    """
    if not rows or any(row["arm"] not in {"rdp", "tiles420"} for row in rows):
        raise ValueError("missing wheel comparison")
    if len({swipe_steps(r.get("web_contacts", 2)) for r in rows}) != 1:
        raise ValueError("cannot mix one- and two-finger campaigns")
    result = summarize(rows, baseline="rdp")
    for arm, totals in result.items():
        group = [r for r in rows if r["arm"] == arm]
        actions = [[e for e in r["events"] if e[1] == "pointer"] for r in group]
        frames = [[e for e in r["events"] if e[1] == "frame"][1:] for r in group]
        totals["dispatch_rate"] = dist(
            1000 * (len(a)-1) / (a[-1][0] - a[0][0]) for a in actions
        )
        for index, label in ((0, "first"), (-1, "last")):
            totals[f"{label}_command_to_image_ms"] = dist(
                f[index][0] - a[index][0] for f, a in zip(frames, actions, strict=True)
            )
    return result


def summarize(rows, *, baseline="avc"):
    result = {}
    for arm in (baseline, "tiles420"):
        values = [r for r in rows if r["arm"] == arm]
        measures = [r["summary"] for r in values]
        units = {r.get("unit") for r in measures}
        if len(units) != 1:
            raise ValueError("cannot combine trials with different scroll units")
        timings = [v for r in measures for v in r["command_to_image_ms"]]
        result[arm] = {
            "trials": len(values),
            **{k: sum(r[k] for r in measures) for k in ("moves", "commands", "gtk", "markers", "scroll_units")},
            **({"unit": measures[0]["unit"]} if "unit" in measures[0] else {}),
            **{k: dist(r[k] for r in measures) for k in (
                "event_rate", "marker_fps", "first_move_to_image_ms", "last_move_to_image_ms",
            )},
            "frame_gap_ms": dist(v for r in measures for v in r["frame_gaps_ms"]),
            "input_gap_ms": dist(v for r in measures for v in r["input_gaps_ms"]),
            "command_to_image_ms": dist(timings) if timings else None,
            "unpaired_trials": sum(not r["command_to_image_ms"] for r in measures),
            "exact_final": sum(r["final_quality"]["exact_rgb"] for r in values),
            "scroll_down_bytes": sum(r["scroll_down_bytes"] for r in values),
            "total_down_bytes": sum(r["rx"] for r in values),
            "cpu_s": dist(r["guest"]["resources"]["cpu_usec"] / 1e6 for r in values),
            "peak_mib": dist(r["guest"]["resources"]["peak_bytes"] / 1048576 for r in values),
        }
    return result
