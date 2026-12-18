"""Relate synthetic Android marker reads to ordered draw ACKs and GTK events.

No clock origin is shared across machines. Only same-clock intervals are
subtracted. The residual covers both links, the tunnel and scheduling outside
the worker. This is diagnostic data, never an RDP comparison score.
"""
from __future__ import annotations

from bisect import bisect_right
import math

from .display_analysis import dist
from .display_android_score import verify
from .display_pointer import TAPS


def _worker_times(row, packets, command_count):
    trace = row["guest"].get("timing")
    if not trace:
        raise ValueError("missing diagnostic trace")
    if (any(kind == "omitted" or not math.isfinite(t) or t < 0 for t, kind, _ in trace)
            or any(a[0] > b[0] for a, b in zip(trace, trace[1:]))):
        raise ValueError("incomplete worker timeline")
    writes = [(t, 0x54 if kind == "patch" else 0x48, n)
              for t, kind, n in trace if kind in ("patch", "video")]
    if len(writes) != len(packets) or any(
        (tag, size) != (pkt[3], pkt[5]) for (_, tag, size), pkt in zip(writes, packets)
    ):
        raise ValueError("worker frames differ from received packets")
    stamps = {label: [t for t, kind, _ in trace if kind == label]
              for label in ("input", "dispatch", "dispatched", "app", "sample")}
    if (any(len(stamps[k]) != command_count for k in ("input", "dispatch", "dispatched", "app"))
            or any(value for _, label, value in trace if label == "dispatched")):
        raise ValueError("missing command, dispatch failure or unexpected worker action")
    # The GTK log appears both in the ordered trace (rounded milliseconds)
    # and as nanosecond event records. Verify their inter-event distances.
    gtk = row["guest"]["inputs"]["pointer"]
    for i, item in enumerate(gtk):
        arrived, sent, app = (stamps[k][i] for k in ("input", "dispatch", "app"))
        delta = (item[4] - gtk[0][4]) / 1e6
        if (not arrived <= sent <= app or stamps["dispatched"][i] < sent
                or abs(app - stamps["app"][0] - delta) > .011):
            raise ValueError("worker and GTK input timelines disagree")
    return stamps, [t for t, _, _ in writes]


def _server_intervals(worker, last, index, elapsed):
    stamps, writes = worker
    arrived, sent, app = (stamps[key][last] for key in ("input", "dispatch", "app"))
    write = writes[index]
    samples = stamps["sample"]
    start = bisect_right(samples, write) - 1
    # More than one input can be visible in one capture. A frame is
    # attributed to the *last* app event represented by its marker.
    if start < 0 or samples[start] < app:
        raise ValueError("packet predates its GTK marker")
    capture = samples[start]
    residual = elapsed - (write - arrived)
    # The guest's timestamps are rounded to 0.01 ms. Device clocks can be
    # coarser. Keep small signed residuals instead of clipping them to zero.
    if residual < -1:
        raise ValueError("impossible cross-host duration")
    return {
        "worker_queue": sent - arrived,
        "dispatch_to_gtk": app - sent,
        "gtk_to_capture": capture - app,
        "capture_to_write": write - capture,
        "worker_total": write - arrived,
        "outside_worker": residual,
    }


def timeline(row):
    """Return one entry per new marker, preserving coalesced input counts."""
    verify(row)
    packets = [p for p in row["packets"] if p[1] == "receive"]
    acks = [p[0] for p in row["packets"] if p[1] == "ack"]
    touches = [event[0] for event in row["events"] if event[1] == "touchend"]
    commands = [event[0] for event in row["events"] if event[1] == "pointer"]
    frames = [event for event in row["events"] if event[1] == "frame"]
    starts = row["observer"].get("read_starts")
    if "read_starts" in row["observer"] and (not isinstance(starts, list) or len(starts) != len(frames)):
        raise ValueError("incomplete marker read times")
    traced = bool(row.get("instrumented"))
    if traced != ("timing" in row["guest"]):
        raise ValueError("unmarked or missing instrumentation")
    worker = _worker_times(row, packets, len(commands)) if traced else None
    result = []
    done = 0
    previous = 0
    for i, frame in enumerate(frames):
        if len(frame) != 7 or type(frame[6]) is not int:
            raise ValueError("draw sequence was not recorded")
        visible, _, code, _, _, _, seq = frame
        if (not previous < seq <= len(acks) or acks[seq - 1] > visible
                or seq < len(acks) and acks[seq] < visible):
            raise ValueError("marker read occurred outside its ACK interval")
        previous = seq
        if starts is not None:
            point = starts[i]
            if (not isinstance(point, list) or len(point) != 2
                    or type(point[0]) is not int or point[0] != seq
                    or type(point[1]) not in (int, float) or not math.isfinite(point[1])
                    or not acks[seq - 1] <= point[1] <= visible):
                raise ValueError("marker read cannot precede its ACK or finish before it starts")
        if i == 0:
            continue
        count = code - (0xa000 if i <= TAPS else 0xa400)
        last = count - 1
        if not done < count <= len(commands):
            raise ValueError("unexpected marker order")
        sent = commands[last]
        received = packets[seq - 1][0]
        ack = acks[seq - 1]
        if not sent <= received <= ack <= visible:
            raise ValueError("noncausal Android observation")
        phase = "tap" if i <= TAPS else "drag" if sent <= touches[-1] else "coast"
        intervals = {
            "coalescing": sent - commands[done],
            "last_to_receive": received - sent,
            "receive_to_ack": ack - received,
            # This ACK belongs to the canvas sampled by the observer. The
            # observer can skip intermediate frames between polls.
            "first_to_ack": ack - commands[done],
            "last_to_ack": ack - sent,
            "ack_to_read": visible - ack,
            "first_to_read": visible - commands[done],
            "last_to_read": visible - sent,
        }
        if starts is not None:
            begin = starts[i][1]
            intervals.update(ack_to_poll=begin - ack, readback=visible - begin)
        if phase == "tap":
            intervals["release_to_ack"] = ack - touches[i - 1]
        if worker is not None:
            intervals.update(_server_intervals(worker, last, seq - 1, received - sent))
        result.append({
            "sequence": seq,
            "phase": phase,
            "commands": count - done,
            "ms": {k: round(v, 3) for k, v in intervals.items()},
        })
        done = count
    if done != len(commands):
        raise ValueError("terminal marker incomplete")
    return result


def describe(rows):
    """Separate drag from coast by last command time, never by first output."""
    if (not rows or len({bool(row.get("instrumented")) for row in rows}) != 1
            or len({"read_starts" in row["observer"] for row in rows}) != 1
            or len({row["repairs"] for row in rows}) != 1):
        raise ValueError("cannot mix instrumentation or compression modes")
    markers = [m for row in rows for m in timeline(row)]
    groups = {}
    for phase in ("tap", "drag", "coast"):
        selected = [m for m in markers if m["phase"] == phase]
        if selected:
            groups[phase] = {
                "observations": len(selected),
                "commands": sum(m["commands"] for m in selected),
                "ms": {k: dist([m["ms"][k] for m in selected]) for k in selected[0]["ms"]},
            }
    return groups
