"""Verify the Android → private GNOME → Android visual marker timeline."""
from __future__ import annotations

import math
import re
from urllib.parse import parse_qs

from .display_analysis import dist
from .display_pointer import TAPS, validate_viewer
from .display_swipe import scroll_format


def center(view, orientation):
    w, h = view["width"], view["height"]
    left, top, width, height = view["stage"]
    if (orientation not in ("portrait", "landscape") or (w > h) != (orientation == "landscape")
            or not view["direct"] or view["scroll"] != "true" or not view["unobstructed"]
            or view["viewport"][2] != 1 or min(w, h) < 300
            or width < .75*w or height < .52*h
            or not (0 <= left < left+width <= w+1 and 0 <= top < top+height <= h+1)):
        raise ValueError("unexpected Android viewport or first-use gesture state")
    return left + width/2, top + height/2


def packet_delays(row, first_command):
    """Check every screen sequence, retain receive-to-ACK times during motion."""
    packets = row["packets"]
    stats = row["observer"]["viewer"]
    if (not packets or any(not math.isfinite(p[0]) or p[0] < 0 for p in packets)
            or any(a[0] > b[0] for a, b in zip(packets, packets[1:]))):
        raise ValueError("non-monotonic Android packet timeline")
    inflight = {}
    samples = []
    seq = ack = 0
    for stamp, tag, number, *meta in packets:
        if tag == "receive":
            if (number != seq+1 or len(meta) != 3 or meta[0] not in (0x48, 0x54)
                    or not 0 <= meta[1] <= 255 or not 22 <= meta[2] <= 6*1024*1024 or len(inflight) >= 2):
                raise ValueError("invalid or excessive Android screen packets")
            inflight[number] = stamp
            seq = number
        elif tag == "ack" and number == ack+1 and number in inflight and not meta:
            received = inflight.pop(number)
            if received >= first_command:
                samples.append(round(stamp-received, 3))
            ack = number
        else:
            raise ValueError("invalid Android draw acknowledgement")
    if inflight or not samples or ack != stats["lastAck"] or seq != stats["received"]:
        raise ValueError("incomplete Android packet trace")
    return samples


def verify(row):
    if row.get("arm") != "android":
        raise ValueError("wrong observer")
    resources = row["guest"]["resources"]
    pin = row.get("standby")
    tree = row.get("tree_sha256")
    if (resources.get("standby") != pin or resources.get("tree_sha256") != tree
            or (pin is None) != (tree is None)):
        raise ValueError("unexpected Android guest installation")
    if pin is not None and (
        not isinstance(pin, list) or len(pin) != 2
        or not all(isinstance(x, str) for x in (*pin, tree))
        or not re.fullmatch("[A-Za-z0-9_-]{1,100}", pin[0])
        or any(not re.fullmatch("[0-9a-f]{64}", x) for x in (pin[1], tree))
    ):
        raise ValueError("invalid Android release identity")
    validate_viewer(row, min_reads=TAPS + 3)
    obs = row["observer"]
    stats = obs["viewer"]
    if (stats["width"] != 1366 or stats["height"] != 768 or stats["lastAck"] is None
            or stats["drawn"] != stats["received"] or stats["drawn"] != obs["captures"]
            or stats["dropped"] or stats["queue"] or stats["switchPending"]
            or stats["repaintPending"] or obs["key_packets"]):
        raise ValueError("incomplete Android presentation")
    for scope in ("initial_quality", "final_quality"):
        pic = row[scope]
        if not pic["exact_rgb"] or pic["source_sha256"] != pic["received_sha256"]:
            raise ValueError("Android image differs from GTK reference")
    events = row["events"]
    if (not events or events[0][0] != 0 or not all(math.isfinite(e[0]) for e in events)
            or any(a[0] > b[0] for a, b in zip(events, events[1:]))
            or [e[1] for e in events[:4]] != ["start", "connected", "axis-format", "frame"]
            or events[3][2:5] != [0xa000, 1366, 768] or scroll_format(events) != 5):
        raise ValueError("invalid Android timeline or pixel negotiation")
    query = parse_qs(events[0][2].lstrip("?"))
    if (query.get("peer") != ["fixture"] or query.get("cursor") != ["0"]
            or query.get("monitor") != ["1"] or query.get("codec") != ["h264"]
            or {"chroma444", "desktop"}.intersection(query)
            or any(query.get(k) != ["1"] for k in ("tiles420", "copyrect", "columns", "repeat",
                                                   "axis", "adaptive", "switch"))):
        raise ValueError("unexpected Android codec negotiation")

    if "repairs" in row:
        enabled = row["repairs"] == "atlas"
        packed = stats["repairAtlases"]
        rects = stats["atlasRects"]
        if (row["repairs"] not in ("atlas", "separate")
                or query.get("atlas") != (["1"] if enabled else None)
                or not 0 <= packed <= stats["repeatedEdges"] <= stats["received"]
                or not 3*packed <= rects <= 16*packed or (not enabled and packed)):
            raise ValueError("unexpected Android repair mode")

    view = row["view"]
    cx, cy = center(view, row["orientation"])
    ratio = max(1366/view["stage"][2], 768/view["stage"][3])
    positions = row["contacts"]
    if (len(positions) != 2 * (TAPS+1)
            or any(pos[3] is not True or pos[0] != ("touchend" if i % 2 else "touchstart")
                   or not all(math.isfinite(v) for v in pos[1:3]) for i, pos in enumerate(positions))):
        raise ValueError("missing trusted Android endpoints")
    guest = row["guest"]["inputs"]["pointer"]
    if (not TAPS + 2 <= len(guest) <= 512
            or any(a[4] >= b[4] for a, b in zip(guest, guest[1:]))):
        raise ValueError("invalid GTK sequence")
    taps = []
    for i in range(TAPS):
        t = events[4+i*4:8+i*4]
        if [e[1] for e in t] != ["touchstart", "touchend", "pointer", "frame"]:
            raise ValueError("incomplete Android tap")
        start, end, sent, frame = t
        press, release = positions[2*i:2*i+2]
        if (start[2] != 1 or end[2] or sent[2] != 3 or sent[5]
                or frame[2:5] != [0xa001 + i, 1366, 768]
                or guest[i][:2] != ["release-1", i+1] or not sent[0] <= frame[5] <= frame[0]
                or abs(press[1] - cx - (-32 if i % 2 else 32)) > 1
                or abs(press[2] - cy) > 1 or math.dist(press[1:3], release[1:3]) > 1):
            raise ValueError("tap target or visual confirmation changed")
        expected = (683 + (press[1]-cx)*ratio, 384 + (press[2]-cy)*ratio)
        if any(abs(target-wired) > 2 or abs(actual-wired) > 2
               for target, wired, actual in zip(expected, sent[3:5], guest[i][2:4], strict=True)):
            raise ValueError("incorrect GTK tap coordinates")
        taps.append({"release_ms": round(frame[0]-end[0], 3),
                     "command_ms": round(frame[0]-sent[0], 3),
                     "to_packet_ms": round(frame[5]-sent[0], 3),
                     "decode_and_poll_ms": round(frame[0]-frame[5], 3)})

    tail = events[4+4*TAPS:]
    down, up = positions[-2:]
    if (abs(down[1] - cx) > 1 or abs(up[1] - cx) > 1 or abs(down[2] - cy - 48) > 1
            or abs(up[2] - cy + 48) > 1 or not tail or tail[0][1] != "touchstart"):
        raise ValueError("unexpected swipe endpoints")
    touch = [e for e in tail if e[1].startswith("touch")]
    moves = touch[1:-1]
    if (len(moves) < 3 or touch[-1][1] != "touchend" or touch[-1][2] != 0 or touch[0][2] != 1
            or any(e[1] != "touchmove" or e[2] != 1 for e in moves)
            or any(e[1] not in ("touchstart", "touchmove", "touchend", "frame", "pointer", "axis-unit")
                   for e in tail)):
        raise ValueError("expected one continuous swipe")
    commands = [e for e in tail if e[1] == "pointer"]
    frames = [e for e in tail if e[1] == "frame"]
    if (len(commands) != len(guest)-TAPS or len(frames) < 3 or commands[0][0] < moves[0][0]
            or frames[-1][2] != 0xa400+len(guest)
            or any(e[3:5] != [1366, 768] for e in frames)):
        raise ValueError("unmatched commands, GTK events or final marker")
    for i, (command, actual) in enumerate(zip(commands, guest[TAPS:], strict=True), TAPS+1):
        if (command[2] != 5 or not -2880 <= command[5] < 0
                or command[3:5] != commands[0][3:5] or actual[:2] != ["scroll-down", i]
                or abs(command[3]-actual[2]) > 2 or abs(command[4]-actual[3]) > 2):
            raise ValueError("swipe changed targets or direction")
    drag = down[2] - up[2]
    distance = -sum(c[5] for c in commands) / (16 * ratio)
    if distance < drag - .15:
        raise ValueError("swipe lost part of the contact path")
    visible, done = [], 0
    for frame in frames:
        count = frame[2] - 0xa400 - TAPS
        if not done < count <= len(commands):
            raise ValueError("stale or reversed Android marker")
        for sent in commands[done:count]:
            if frame[0] < sent[0]:
                raise ValueError("Android frame preceded input")
            visible.append(round(frame[0]-sent[0], 3))
        done = count
    elapsed = frames[-1][0] - frames[0][0]
    gaps = [round(b[0]-a[0], 3) for a, b in zip(frames, frames[1:])]
    if elapsed <= 0 or min(gaps) <= 0:
        raise ValueError("invalid Android clock")
    trace = {}
    if "repairs" in row:
        trace["receive_to_ack_ms"] = packet_delays(row, commands[0][0])
        trace["packed_frames"] = stats["repairAtlases"]
        trace["packed_rects"] = stats["atlasRects"]
    return {
        **trace,
        "open_ms": round(events[3][0], 3), "taps": taps, "commands": len(commands),
        "gtk": len(guest)-TAPS, "markers": len(frames),
        "fps": round((len(frames)-1)*1000/elapsed, 2),
        "contact_css": round(drag, 2), "inertia_css": round(distance-drag, 2),
        "swipe_ms": round(touch[-1][0]-touch[0][0], 2),
        "first_response_ms": round(frames[0][0]-moves[0][0], 2),
        "gaps_ms": gaps, "command_to_marker_ms": visible,
    }


def summarize(rows):
    scores = [verify(row) for row in rows]
    taps = [t for score in scores for t in score["taps"]]
    extra = {}
    if any("repairs" in r for r in rows):
        if len({r.get("repairs") for r in rows}) != 1:
            raise ValueError("cannot pool separate and atlas arms")
        extra = {
            "receive_to_ack_ms": dist([v for s in scores for v in s["receive_to_ack_ms"]]),
            "packed_frames": sum(s["packed_frames"] for s in scores),
            "packed_rects": sum(s["packed_rects"] for s in scores),
            "swipe_bytes": sum(r["swipe_bytes"] for r in rows),
        }
    return {
        **extra,
        "open_ms": dist([s["open_ms"] for s in scores]),
        "tap": {name: dist([t[name] for t in taps]) for name in taps[0]},
        "swipe": {key: sum(s[key] for s in scores) for key in ("commands", "gtk", "markers")},
        "first_response_ms": dist([s["first_response_ms"] for s in scores]),
        "command_ms": dist([v for s in scores for v in s["command_to_marker_ms"]]),
        "frame_gap_ms": dist([v for s in scores for v in s["gaps_ms"]]),
        "marker_fps": dist([s["fps"] for s in scores]),
    }
