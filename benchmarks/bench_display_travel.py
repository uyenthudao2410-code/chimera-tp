"""Compare the path of a finger with an unmodified GTK scrolling widget.

The browser runs on Windows. Only the disposable Wayland session receives
the fixed input sequence. No OS input or screenshot API is used on Windows.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
import time

from .bench_display_pair import observe, wait_frame
from .display_analysis import dist
from .display_clients import WebClient, chrome
from .display_pointer import LIMITS, SIZES
from .display_transport import Channel, stage
from .display_swipe import scroll_format
from .run_display_matrix import digest, wait_capacity, write_json
from .bench_display_touch import touch_source


VECTORS = (72, -36, 48, -48)


def score(row):
    guest = row["guest"]
    if (row["exit_code"] or row["errors"] or guest["resources"]["limits"] != LIMITS
            or guest["inputs"]["keys"] or not guest["inputs"].get("focus")
            or any(x.startswith("deferred") for x in row["admission"])):
        raise ValueError("invalid guest, unexpected keyboard input or browser errors")
    trace = guest["inputs"]["travel"]
    if not trace or len(trace) >= 2048 or any(e[0] == "invalid" for e in trace):
        raise ValueError("empty or truncated GTK recording")
    if any(type(r[1]) is not int or r[1] < 0 for r in trace) or any(
            a[1] > b[1] for a, b in zip(trace, trace[1:])):
        raise ValueError("invalid guest clock")
    paints = [r for r in trace if r[0] == "paint"]
    if not paints or any(r[2] != i or not isfinite(r[3]) or r[3] < 0
                         or r[3] > 32000 or r[4:] != [768, 32768] for i, r in enumerate(paints)):
        raise ValueError("invalid GTK marker, geometry or vertical adjustment")
    if not any(r[0] in ("axis", "finger") for r in trace):
        raise ValueError("no motion observed by GTK")
    events = row["events"]
    if (not events or any(not isfinite(e[0]) for e in events)
            or any(a[0] > b[0] for a, b in zip(events, events[1:]))):
        raise ValueError("invalid browser clock")
    frames = [e for e in events if e[1] == "frame"]
    if (not frames or frames[0][2] != 0xA000 or frames[-1][2] != 0xA000 + len(paints) - 1
            or any(e[3:5] != [1366, 768] for e in frames)
            or any(a[2] >= b[2] for a, b in zip(frames, frames[1:]))):
        raise ValueError("missing final adjustment or invalid image sequence")
    units = row.get("units")
    gtk = row.get("gtk")
    if gtk is not None:
        versions = [r for r in trace if r[0] == "gtk"]
        if (gtk not in (3, 4) or len(versions) != 1 or versions[0][2] != gtk
                or units not in ("text", "gtk4", "pixels") or (units == "gtk4" and gtk != 4)):
            raise ValueError("unexpected scrolling widget or units")
        if gtk == 4 and any(len(r) != 6 or r[-1] != 1 for r in trace if r[0] == "axis"):
            raise ValueError("expected GTK surface units")
    tag = scroll_format(events, unit=int(units in ("pixels", "gtk4")))
    if units in ("text", "pixels", "gtk4") and tag != 5:
        raise ValueError("missing negotiated scroll format")
    if any(e[1] == "pointer" and e[2] != tag for e in events):
        raise ValueError("a scroll produced an unexpected mouse command")
    if any(e[0] == "button" for e in trace):
        raise ValueError("a scroll triggered a mouse button")
    if (row["viewer"]["invalid"] or row["viewer"]["key_packets"]
            or len(frames) > row["viewer"]["captures"] or row["viewer"]["poll_ms"] != 4
            or any(e[1] in ("fatal", "disconnect", "no_marker") for e in events)):
        raise ValueError("invalid viewer")
    scale = row["scale"]
    if not isfinite(scale) or not 1 < scale < 6:
        raise ValueError("invalid remote pixels per CSS pixel")
    if any((e[1] in ("touchstart", "touchmove") and e[2] != 1)
           or (e[1] == "touchend" and e[2] != 0) for e in events):
        raise ValueError("unexpected number of contacts")
    starts = [i for i, e in enumerate(events) if e[1] == "touchstart"]
    ends = [i for i, e in enumerate(events) if e[1] == "touchend"]
    if (len(starts) != len(VECTORS) or len(ends) != len(starts)
            or any(e[1] == "touchcancel" for e in events)):
        raise ValueError("incomplete trusted touch sequence")
    result = []
    for i, delta in enumerate(VECTORS):
        begin, release = starts[i], ends[i]
        limit = starts[i + 1] if i + 1 < len(starts) else len(events)
        if not begin < release < limit:
            raise ValueError("invalid touch sequence")
        motions = [e for e in events[begin:release] if e[1] == "touchmove"]
        before = [e for e in events[:begin] if e[1] == "frame"][-1]
        after = [e for e in events[begin:limit] if e[1] == "frame"]
        if (not motions or not after or not any(e[1] == "pointer" for e in events[begin:limit])
                or after[0][0] < motions[0][0]):
            raise ValueError("no GTK response to drag")
        if tag == 5:
            packets = [e for e in events[begin:limit] if e[1] == "pointer"]
            if (any(e[5] * delta >= 0 or not 0 <= e[3] < 1366 or not 0 <= e[4] < 768 for e in packets)
                    or any(e[3:5] != packets[0][3:5] for e in packets)
                    or packets[0][0] < motions[0][0] or packets[-1][0] > events[release][0]):
                raise ValueError("off-target, reversed or late packet")
        if events[release][0] - motions[-1][0] < 150:
            raise ValueError("hold too short to separate drag and kinetic scrolling")
        # The marker and the adjustment are recorded by the same paint callback.
        initial = paints[before[2] - 0xA000][3]
        position = paints[after[-1][2] - 0xA000][3]
        distance = position - initial
        target = delta * scale
        if distance * target <= 0:
            raise ValueError("drag direction reversed")
        if tag == 5:
            command = -sum(e[5] for e in packets) / 16
            # A calibrated surface sends smaller deltas. Always compare
            # the displayed distance against the actual finger path.
            gain = 2.5 if units == "gtk4" else 1
            if abs(command * gain - target) > gain / 16 + 1e-6:
                raise ValueError("wire distance does not match the selected profile")
        timestamps = [e[0] for e in after]
        result.append({
            "drag_css": delta, "expected_px": round(target, 3), "actual_px": round(distance, 3),
            "ratio": round(distance / target, 5),
            "error_css": round((distance - target) / scale, 3),
            **({"command_px": command} if tag == 5 else {}),
            "frames": len(after),
            "first_ms": round(after[0][0] - motions[0][0], 3),
            "settled_after_move_ms": round(after[-1][0] - motions[-1][0], 3),
            "after_lift": sum(t > events[release][0] for t in timestamps),
            "gap_ms": dist([b - a for a, b in zip(timestamps, timestamps[1:])]) if len(after) > 1 else None,
        })
    return result


def drive(client, row):
    if not client.channel.touch or not client.channel.travel:
        raise RuntimeError("travel requires the isolated scrolling fixture")
    client.start()
    wait_frame(client, 0xA000, 0, 15)
    observe(client, .45)
    page = client.page
    x, y, scale = page.evaluate("""() => {
        const button = document.querySelector('#btnCapScrollMode');
        if (button.getAttribute('aria-pressed') !== 'true') button.click();
        if (button.getAttribute('aria-pressed') !== 'true')
           throw Error('one-finger scrolling unavailable');
        const stage = document.querySelector('#tvStage').getBoundingClientRect();
        const x = Math.round(stage.left + stage.width/2);
        const y = Math.round(stage.top + stage.height/2);
        for (const dy of [-42, 0, 42]) {
          if (!document.elementFromPoint(x, y+dy)?.closest('#tvZoomLayer'))
            throw Error('control obstructs the drag path');
        }
        return [x,y,Math.max(1366/stage.width,768/stage.height)];
    }""")
    row.update(scale=scale, origin=[x, y])
    if not page.evaluate("""unit => {
        const select = document.querySelector('#tvScrollUnits');
        if (select?.value !== 'text' || select.disabled) return false;
        if (unit !== 'text') {
          select.value = unit;
          select.dispatchEvent(new Event('change', {bubbles: true}));
        }
        return select.value === unit && !select.disabled;
    }""", row["units"]):
        raise ValueError("expected negotiated scrolling in requested mode")
    cdp = page.context.new_cdp_session(page)

    def fire(kind, offset=None):
        if client.channel.proc.poll() is not None:
            raise RuntimeError("private viewer unavailable")
        points = [] if offset is None else [{"id": 1, "x": x, "y": y + offset}]
        cdp.send("Input.dispatchTouchEvent", {"type": "touch" + kind, "touchPoints": points})

    for delta in VECTORS:
        start = delta / 2
        fire("Start", start)
        for step in range(1, abs(delta) // 4 + 1):
            time.sleep(.016)
            fire("Move", start - (4 if delta > 0 else -4) * step)
        observe(client, .26)
        fire("End")
        observe(client, .50)
    observe(client, .4)


def trial(browser, peer, archive, row):
    channel = Channel(peer, archive, "web", 30, 3, touch=True, travel=True, gtk4=row["gtk"] == 4,
                      guest_start="quiet")
    client = WebClient(channel, browser, "touch", touch_size=SIZES[row["orientation"]], poll_ms=4)
    try:
        channel.start()
        try:
            drive(client, row)
        finally:
            client.close()
    finally:
        channel.close()
        row.update(events=client.events, errors=client.errors, viewer=client.stats, guest=channel.metadata,
                   rx=channel.rx, tx=channel.tx, exit_code=channel.proc.returncode if channel.proc else None,
                   admission=[s for s in channel.messages if s.startswith(("admission", "deferred"))])
        if row.get("exit_code"):
            row["messages"] = [s[:300] for s in channel.messages[-10:]]
    row["drags"] = score(row)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--peer", default="svhome")
    parser.add_argument("--native", type=Path, required=True)
    parser.add_argument("--codec", type=Path, required=True)
    parser.add_argument("--orientation", choices=tuple(SIZES), required=True)
    parser.add_argument("--gtk", type=int, choices=(3, 4), default=3)
    parser.add_argument("--units", choices=("text", "gtk4", "pixels"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.units == "gtk4" and args.gtk != 4:
        parser.error("the GTK 4 profile requires a GTK 4 guest")
    if args.out.exists():
        raise FileExistsError(args.out)
    row = {
        "schema": 1, "peer": args.peer, "orientation": args.orientation, "gtk": args.gtk,
        "units": args.units or ("gtk4" if args.gtk == 4 else "text"),
        "at": datetime.now(timezone.utc).isoformat(),
        "sources": {**touch_source(), "benchmarks/bench_display_travel.py": digest(__file__)},
        "scope": f"Chrome CDP trusted touch and GTK {args.gtk} ScrolledWindow, Wayland, 1366x768",
        "native": digest(args.native), "codec": digest(args.codec), "ok": False,
    }
    try:
        row["capacity"] = wait_capacity(args.peer, 900)
        archive = stage(args.peer, native=args.native, codec=args.codec)
        row["bundle_sha256"] = Path(archive).stem
        with chrome() as browser:
            row["chrome"] = browser.version
            trial(browser, args.peer, archive, row)
        if row["sources"] != {**touch_source(), "benchmarks/bench_display_travel.py": digest(__file__)}:
            raise ValueError("source changed during the test")
        row["ok"] = True
        print(args.orientation, row["drags"])
    except Exception as exc:
        row["failure"] = f"{type(exc).__name__}: {str(exc)[:460]}"
        print(row["failure"], row.get("admission"), row.get("messages"))
        raise
    finally:
        write_json(args.out, row)


if __name__ == "__main__":
    main()
