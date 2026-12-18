"""Command-to-image comparison with the local Microsoft RDP control.

The Microsoft control and the web viewer have different device front ends.
Only the command dispatch to marker readback interval is comparable here.
Use the same isolated GTK window, coordinates, marker, poll interval and
SSH transport. Each received scroll event advances the same number of rows,
independent of the native wheel unit. This is not a phone hardware test.
"""
from __future__ import annotations

from math import isfinite

from . import display_swipe
from .bench_display_pair import observe, wait_frame
from .display_analysis import dist, picture_quality
from .display_clients import MicrosoftClient
from .display_transport import BUDGET, Channel, GUEST_MEMORY_MIB, GUEST_TASKS

LIMITS = {
    "memory_mib": GUEST_MEMORY_MIB, "memory_high_mib": GUEST_MEMORY_MIB * 4 // 5,
    "swap_bytes": 0, "tasks": GUEST_TASKS, "cpu_quota_pct": BUDGET["cpu_quota_pct"],
}


TAPS = 8
MOVES = 12
SIZES = {"portrait": (390, 844), "landscape": (844, 390)}


def pointer_samples(events, received, orientation):
    """Use a clock local to each viewer from first dispatch through marker readback."""
    if orientation not in SIZES:
        raise ValueError("unknown pointer geometry")
    portrait = orientation == "portrait"
    scroll_tag = display_swipe.scroll_format(events)
    commands = [e for e in events if e[1] == "pointer"]
    frames = [e for e in events if e[1] == "frame"]
    count = TAPS + MOVES
    if len(commands) != count or len(frames) != count + 1 or len(received) != count:
        raise ValueError("missing or duplicate pointer response")
    if [e[1] for e in events if e[1] in ("pointer", "frame")] != ["frame"] + ["pointer", "frame"] * count:
        raise ValueError("pointer command and response out of order")
    if (any(len(e) != 6 or not isfinite(e[0]) for e in commands)
            or any(len(e) < 5 or not isfinite(e[0]) for e in frames)
            or any(len(e) != 5 or not all(isfinite(x) for x in e[1:]) for e in received)):
        raise ValueError("invalid pointer sample")
    if any(b[-1] <= a[-1] for a, b in zip(received, received[1:])):
        raise ValueError("non-monotonic GTK event time")
    if frames[0][0] < 0 or frames[0][2:5] != [0xa000, 1366, 768]:
        raise ValueError("invalid initial pointer frame")
    taps, scrolls = [], []
    for i, (command, frame, gtk) in enumerate(zip(commands, frames[1:], received, strict=True), 1):
        tap = i <= TAPS
        x, y = (683, 558) if portrait else (684, 496)
        if tap:
            right, left = (799, 567) if portrait else (759, 610)
            x, y = (right if i % 2 else left), 384
        code = (0xa000 if tap else 0xa400) + i
        if (command[2] != (3 if tap else scroll_tag) or command[3:5] != [x, y]
                or not isfinite(command[5]) or (command[5] != 0 if tap else command[5] >= 0)):
            raise ValueError("pointer target or direction changed")
        if gtk[:2] != ["release-1" if tap else "scroll-down", i]:
            raise ValueError("unmatched GTK event")
        if abs(gtk[2] - x) > 2 or abs(gtk[3] - y) > 2:
            raise ValueError("pointer coordinates changed at receiver")
        if frame[2:5] != [code, 1366, 768] or not frames[i-1][0] <= command[0] <= frame[0]:
            raise ValueError("invalid pointer frame or timing")
        (taps if tap else scrolls).append(round(frame[0] - command[0], 3))
    return {
        "open_ms": round(frames[0][0], 2), "tap_ms": dist(taps), "scroll_ms": dist(scrolls),
        "samples_ms": {"tap": taps, "scroll": scrolls},
    }


def rdp_exercise(client, row):
    client.start()
    wait_frame(client, 0xa000, 0, 16)
    observe(client, .45)
    first = client.snapshot()
    before = client.channel.rx
    for i in range(1, TAPS + MOVES + 1):
        if i == TAPS + 1:
            row["tap_down_bytes"] = client.channel.rx - before
            before = client.channel.rx
        start = len(client.events)
        client.pointer(row["orientation"])
        wait_frame(client, (0xa000 if i <= TAPS else 0xa400) + i, start)
        if i <= TAPS:
            observe(client, .062)
    observe(client, .71)
    row["scroll_down_bytes"] = client.channel.rx - before
    return first, client.snapshot()


def validate_viewer(row, *, min_reads=1 + TAPS + MOVES):
    """Require the configured rendering path and decodable live markers."""
    stats = row["observer"]
    if (row["errors"] or row["exit_code"] != 0 or stats.get("poll_ms") != 4
            or row["guest"]["resources"]["limits"] != LIMITS
            or stats.get("reads", 0) < min_reads):
        raise ValueError("failed observer or changed guest settings")
    if row["arm"] == "rdp":
        # The RDP client polls the blank control even before first paint.
        if (stats.get("invalid_live") != 0 or stats.get("exit_code") != 0
                or not any(e[1:] == ["renderer", "software"] for e in row["events"])):
            raise ValueError("unverified RDP renderer, observer or live image")
    elif stats["invalid"] or stats["viewer"]["errors"]:
        raise ValueError("invalid browser read or decoder error")


def measure_rdp(peer, archive, row, program, *, swipe=False):
    channel = Channel(peer, archive, "rdp", 30, 3, rdp_pointer=True, guest_start="quiet")
    client = MicrosoftClient(channel, program, "software", poll_ms=4)
    try:
        channel.start()
        try:
            exercise = display_swipe.exercise_wheel if swipe else rdp_exercise
            first, final = exercise(client, row)
        finally:
            client.close()
    finally:
        channel.close()
        row.update(
            events=client.events, errors=client.errors, observer=client.stats, guest=channel.metadata,
            rx=channel.rx, tx=channel.tx, exit_code=channel.proc.returncode if channel.proc else None,
            admission=[s for s in channel.messages if s.startswith(("admission", "capacity", "deferred"))],
        )
    if (client.errors or row["exit_code"] != 0 or client.stats.get("exit_code") != 0
            or not channel.reference or not channel.final_reference):
        raise RuntimeError("incomplete RDP control, guest or reference")
    validate_viewer(row, min_reads=3 if swipe else 1 + TAPS + MOVES)
    row["initial_quality"] = picture_quality(first, channel.reference)
    row["final_quality"] = picture_quality(final, channel.final_reference, full=True)
    inputs = row["guest"]["inputs"].get("pointer", [])
    if swipe:
        row["summary"] = display_swipe.score(row["events"], inputs, wheel=row["orientation"])
    else:
        row["summary"] = pointer_samples(row["events"], inputs, row["orientation"])


def compare_pointer(rows):
    """Re-score both endpoints. Preserve weak samples and reject missing or spurious actions."""
    if not rows:
        raise ValueError("no valid trials")
    observations = {}
    for row in rows:
        validate_viewer(row)
        if (not row["ok"] or row["arm"] not in ("rdp", "tiles420")
                or "trace" in row["guest"]["resources"]):
            raise ValueError("ineligible command trial")
        index = row["turn"], row["orientation"]
        pair = observations.setdefault(index, {})
        if row["arm"] in pair:
            raise ValueError("duplicate arm")
        inputs = row["guest"]["inputs"]["pointer"]
        proof = pointer_samples(row["events"], inputs, row["orientation"])
        if row["dispatch_summary"] != proof:
            raise ValueError("changed command-to-image trace")
        pair[row["arm"]] = proof
    if any(set(pair) != {"rdp", "tiles420"} for pair in observations.values()):
        raise ValueError("unmatched observations")

    results = {}
    for arm in ("rdp", "tiles420"):
        group = [r for r in rows if r["arm"] == arm]
        durations = [p[arm] for p in observations.values()]
        results[arm] = {
            "trials": len(group),
            "open_ms": dist(r["open_ms"] for r in durations),
            "tap_ms": dist(v for r in durations for v in r["samples_ms"]["tap"]),
            "scroll_ms": dist(v for r in durations for v in r["samples_ms"]["scroll"]),
            "first_scroll_ms": dist(r["samples_ms"]["scroll"][0] for r in durations),
            "initial_exact": sum(r["initial_quality"]["exact_rgb"] for r in group),
            "final_exact": sum(r["final_quality"]["exact_rgb"] for r in group),
            "rx": sum(r["rx"] for r in group),
            "tx": sum(r["tx"] for r in group),
            "tap_down_bytes": sum(r["tap_down_bytes"] for r in group),
            "scroll_down_bytes": sum(r["scroll_down_bytes"] for r in group),
            "cpu_s": dist(r["guest"]["resources"]["cpu_usec"]/1e6 for r in group),
            "peak_mib": dist(r["guest"]["resources"]["peak_bytes"]/1048576 for r in group),
            "invalid_live_reads": sum(r["observer"].get("invalid_live", r["observer"]["invalid"]) for r in group),
        }
    return results
