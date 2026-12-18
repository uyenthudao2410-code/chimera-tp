"""Measure touch feedback on a disposable GNOME Wayland session via Chrome.

The default control removes only the negotiated lossless tiles capability
from the private WS handshake. With --rdp, compare pointer dispatch to image
on the installed Microsoft control at the same fixed desktop coordinates.
No real desktop receives input. Neither SSH nor guest timestamps are mixed
with the browser clock when calculating touch-to-image latency.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import time
from urllib.parse import parse_qs

from . import display_swipe
from .bench_display_pair import client_binary, observe, wait_frame
from .display_pointer import (
    LIMITS, MOVES, SIZES, TAPS, compare_pointer, measure_rdp, pointer_samples, validate_viewer,
)
from .display_analysis import dist, picture_quality
from .display_clients import WebClient, chrome
from .display_transport import Channel, stage
from .run_display_matrix import digest, fingerprints, wait_capacity, write_json


def touch_source():
    root = Path(__file__).resolve().parent
    return {
        **fingerprints(),
        "benchmarks/bench_display_touch.py": digest(Path(__file__)),
        "benchmarks/display_pointer.py": digest(root / "display_pointer.py"),
        "benchmarks/display_swipe.py": digest(root / "display_swipe.py"),
    }


STAGES = ("dispatch", "handler", "wire_to_first_image", "browser", "stamp_to_marker")


def stage_samples(events):
    """Split the closed loop using only timestamps from the same page.

    'dispatch' includes Chrome scheduling after the browser timestamp. It
    cannot account for a physical panel's touch sampling or display scanout.
    """
    samples = {name: {stage: [] for stage in STAGES} for name in ("tap", "scroll")}
    touches = [e for e in events if e[1] == "touchmove" or (e[1] == "touchend" and not e[2])]
    packets = [e for e in events if e[1] == "pointer"]
    frames = [e for e in events if e[1] == "frame"]
    for event, packet, frame in zip(touches[:-1], packets, frames[1:], strict=True):
        stamp, receipt, sent, arrived, drawn = event[3], event[0], packet[0], frame[5], frame[0]
        if arrived is None or not 0 <= stamp <= receipt + .2 or not receipt <= sent <= arrived <= drawn:
            raise ValueError("invalid touch or transport timeline")
        row = samples["tap" if packet[2] == 3 else "scroll"]
        for key, value in zip(STAGES, (receipt-stamp, sent-receipt, arrived-sent, drawn-arrived, drawn-stamp)):
            row[key].append(round(value, 3))
    return samples


def verify_events(events, received):
    """Bind each trusted gesture to one packet, one GTK event and one marker."""
    commands = [e for e in events if e[1] == "pointer"]
    frames = [e for e in events if e[1] == "frame"]
    touches = [e for e in events if e[1] == "touchmove" or (e[1] == "touchend" and not e[2])]
    total = TAPS + MOVES
    scroll_tag = display_swipe.scroll_format(events)
    if (len(commands), len(received), len(frames), len(touches)) != (total, total, total + 1, total + 1):
        raise ValueError(f"unmatched wire/GTK/frames/touches {len(commands), len(received), len(frames), len(touches)}")
    if frames[0][2] != 0xa000 or touches[-1][1] != "touchend":
        raise ValueError("invalid initial state or unterminated swipe")
    taps, scrolls = [], []
    for i, (event, packet, guest, frame) in enumerate(zip(touches[:-1], commands, received, frames[1:]), 1):
        tap = i <= TAPS
        expected = (0xa000 if tap else 0xa400) + i
        if frame[2] != expected or frame[3:5] != [1366, 768]:
            raise ValueError("wrong or non-native frame")
        if (event[1], event[2]) != (("touchend", 0) if tap else ("touchmove", 2)):
            raise ValueError("unexpected contact count")
        if packet[2] != (3 if tap else scroll_tag) or (not tap and packet[5] >= 0):
            raise ValueError("unexpected pointer action")
        if guest[:2] != ["release-1" if tap else "scroll-down", i]:
            raise ValueError(f"unexpected GTK input {guest[:2]} at {i}")
        if abs(guest[2] - packet[3]) > 2 or abs(guest[3] - packet[4]) > 2:
            raise ValueError(f"gesture target mismatch {guest[2:4]} vs {packet[3:5]}")
        if not frames[i - 1][0] <= event[0] <= packet[0] <= frame[0]:
            raise ValueError("invalid timing order")
        (taps if tap else scrolls).append(round(frame[0] - event[0], 3))
    return {
        "open_ms": round(frames[0][0], 2), "tap_ms": dist(taps), "scroll_ms": dist(scrolls),
        "samples_ms": {"tap": taps, "scroll": scrolls},
    }


def exercise(client, row):
    client.start()
    wait_frame(client, 0xa000, 0, 15)
    observe(client, .45)
    query = parse_qs(next(e[2] for e in client.events if e[1] == "start").lstrip("?"))
    if (query.get("tiles420") == ["1"]) != (row["arm"] == "tiles420"):
        raise ValueError("configuration mismatch")
    if (query.get("columns") != ["1"] or query.get("axis") != ["1"] or "chroma444" in query
            or query.get("switch") != ["1"] or query.get("adaptive") != ["1"]):
        raise ValueError("expected a negotiated mobile video socket")
    page = client.page
    cdp = page.context.new_cdp_session(page)
    cx, cy = page.evaluate("""() => {
      const r = document.getElementById('tvStage').getBoundingClientRect();
      const x = Math.round(r.left + r.width/2), y = Math.round(r.top + r.height/2);
      for (const dx of [-36,0,36]) {
        for (const dy of [-48,0,48]) {
          if (!document.elementFromPoint(x+dx, y+dy)?.closest('#tvZoomLayer'))
            throw Error('fixture is obstructed');
        }
      }
      return [x,y];
    }""")

    def touch(kind, *points):
        if not client.channel.touch or client.channel.proc.poll() is not None:
            raise RuntimeError("private touch channel stopped")
        cdp.send("Input.dispatchTouchEvent", {
            "type": "touch" + kind,
            "touchPoints": [dict(x=cx+x, y=cy+y, id=i+1) for i, (x, y) in enumerate(points)],
        })

    row["origin"] = [cx, cy]
    first = client.snapshot()
    before = client.channel.rx
    for i in range(TAPS):
        index = len(client.events)
        touch("Start", ((-1 if i % 2 else 1) * 32, 0))
        touch("End")
        wait_frame(client, 0xa001 + i, index)
        observe(client, .062)
    row["tap_down_bytes"] = client.channel.rx - before
    before = client.channel.rx
    touch("Start", (-36, 48), (36, 48))
    # Closed-loop steps pair each delivered input with a distinct drawing.
    # This measures response latency, not sustained swipe throughput.
    for i in range(MOVES):
        index = len(client.events)
        y = 48 - 8 * (i + 1)
        touch("Move", (-36, y), (36, y))
        wait_frame(client, 0xa401 + TAPS + i, index)
    observe(client, .16)
    touch("End")
    observe(client, .55)
    row["scroll_down_bytes"] = client.channel.rx - before
    return first, client.snapshot()


def measure(peer, archive, row, *, swipe=False):
    with chrome() as browser:
        row["chrome"] = browser.version
        channel = Channel(peer, archive, "web", 30, 3, touch=True, guest_start="quiet")
        client = WebClient(channel, browser, "touch", touch_size=SIZES[row["orientation"]],
                           poll_ms=4, avc_only=row["arm"] == "avc")
        try:
            channel.start()
            try:
                first, final = (display_swipe.exercise if swipe else exercise)(client, row)
            finally:
                client.close()
        finally:
            channel.close()
            row.update(
                events=client.events, errors=client.errors, observer=client.stats, guest=channel.metadata,
                rx=channel.rx, tx=channel.tx, exit_code=channel.proc.returncode if channel.proc else None,
                admission=[s for s in channel.messages if s.startswith(("admission", "capacity", "deferred"))],
            )
        if client.errors or row["exit_code"] != 0 or not channel.reference or not channel.final_reference:
            raise RuntimeError("incomplete client, guest or reference")
        validate_viewer(row, min_reads=3 if swipe else TAPS + MOVES + 1)
        row["initial_quality"] = picture_quality(first, channel.reference)
        row["final_quality"] = picture_quality(final, channel.final_reference, full=True)
        inputs = row["guest"]["inputs"].get("pointer", [])
        if swipe:
            row["summary"] = display_swipe.score(row["events"], inputs, contacts=row.get("web_contacts", 2))
        else:
            row["summary"] = verify_events(row["events"], inputs)
            row["stage_samples_ms"] = stage_samples(row["events"])


def summary(rows):
    result = {}
    for arm in ("avc", "tiles420"):
        values = [r for r in rows if r["arm"] == arm]
        result[arm] = {
            "trials": len(values),
            "stages_ms": {
                mode: {
                    key: dist(t for r in values for t in r["stage_samples_ms"][mode][key])
                    for key in STAGES
                } for mode in ("tap", "scroll")
            },
            "copies": sum(r["observer"]["viewer"]["copies"] for r in values),
            "open_ms": dist(r["summary"]["open_ms"] for r in values),
            "tap_ms": dist(t for r in values for t in r["summary"]["samples_ms"]["tap"]),
            "scroll_ms": dist(t for r in values for t in r["summary"]["samples_ms"]["scroll"]),
            "exact_initial": sum(r["initial_quality"]["exact_rgb"] for r in values),
            "exact_final": sum(r["final_quality"]["exact_rgb"] for r in values),
            "total_down_bytes": sum(r["rx"] for r in values),
            "tap_down_bytes": sum(r["tap_down_bytes"] for r in values),
            "scroll_down_bytes": sum(r["scroll_down_bytes"] for r in values),
            "cpu_s": dist(r["guest"]["resources"]["cpu_usec"] / 1e6 for r in values),
            "peak_mib": dist(r["guest"]["resources"]["peak_bytes"] / 1048576 for r in values),
        }
    return result


def verify_trial(row, case, *, rdp, swipe=False):
    """Apply the same evidence checks to fresh and resumed measurements."""
    if not row["ok"] or any(row.get(k) != value for k, value in case.items()):
        raise ValueError("trial does not match scheduled conditions")
    validate_viewer(row, min_reads=3 if swipe else TAPS + MOVES + 1)
    events, inputs = row["events"], row["guest"]["inputs"]["pointer"]
    if swipe:
        if case["arm"] == "rdp" and not rdp:
            raise ValueError("RDP wheel not enabled")
        wheel = case["orientation"] if case["arm"] == "rdp" else None
        if rdp:
            target = display_swipe.WHEEL_TARGETS[case["orientation"]]
            actions = [e for e in events if e[1] == "pointer"]
            if any(tuple(e[3:5]) != target for e in actions):
                raise ValueError("wrong swipe target")
        contacts = case.get("web_contacts", 2)
        if row.get("web_contacts", 2) != contacts:
            raise ValueError("changed contact count")
        if display_swipe.score(events, inputs, wheel=wheel, contacts=contacts) != row["summary"]:
            raise ValueError("changed continuous swipe measurements")
        return
    if case["arm"] != "rdp":
        if verify_events(events, inputs) != row["summary"] or stage_samples(events) != row["stage_samples_ms"]:
            raise ValueError("changed browser measurements")
    if rdp:
        timing = pointer_samples(events, inputs, case["orientation"])
        if row.get("dispatch_summary") != timing or (case["arm"] == "rdp" and row["summary"] != timing):
            raise ValueError("changed pointer measurements")


def run(args):
    contacts = getattr(args, "contacts", 2)
    if not args.swipe and contacts != 2:
        raise ValueError("one-finger continuous replay requires --swipe")
    steps = display_swipe.swipe_steps(contacts)
    target = args.out
    target.mkdir(parents=True, exist_ok=args.resume)
    marker = target / "manifest.json"
    if args.resume and (not marker.exists() or (target / "complete.json").exists()):
        raise ValueError("resume an incomplete set only")
    source = touch_source()
    if args.rdp:
        directory = target / (f"adapter-{time.time_ns()}" if args.resume else "adapter")
        program, ax_hash = client_binary(directory)
    wait_capacity(args.peer, args.admission_timeout)
    archive = stage(args.peer, native=args.native, codec=args.codec)
    plan = []
    for turn in range(args.rounds):
        for index, name in enumerate(SIZES):
            arms = ["rdp" if args.rdp else "avc", "tiles420"]
            if (index + turn) % 2:
                arms.reverse()
            for arm in arms:
                case = {"turn": turn + 1, "orientation": name, "arm": arm}
                if args.swipe:
                    case["web_contacts"] = contacts
                plan.append(case)
    manifest = {
        "schema": "chimera.mobile-wayland.v1", "peer": args.peer, "limits": LIMITS,
        "bundle_sha256": Path(archive).stem, "sources": source, "plan": plan,
        "web_scroll": {"version": 1, "mode": "text", "unit": "1/16 remote pixel"},
        "scope": "Chrome CDP to private GTK guest to browser marker, SSH TCP, 1366x768, 4 ms polling",
        "timing": "touchend or touchmove at document capture to next verified image, one input at a time",
    }
    if args.rdp:
        manifest.update(
            schema="chimera.mobile-pointer.v1", mstscax_sha256=ax_hash, rdp_renderer="software",
            scope="Chrome mobile CDP vs Microsoft ActiveX, private GTK, 1366x768, SSH TCP, poll 4 ms",
            timing="pointer dispatch to next verified marker per viewer, single outstanding action",
            limits_of_comparison=(
                "RDP receives mouse input on its own control. Chrome receives emulated touch. "
                "The guest redraws identically for one smooth step or one wheel notch. "
                "No physical phone, panel latency or kinetic throughput is measured."
            ),
        )
    if args.swipe:
        manifest.update(
            schema="chimera.mobile-swipe.v1",
            timing="client-local input and decoded marker clocks, no wait between submissions for image feedback",
            web_contacts=contacts, steps=steps, span_css_px=display_swipe.SPAN, target_hz=display_swipe.HZ,
            hold_ms=display_swipe.HOLD_MS,
            limits_of_comparison=(
                "Trusted Chrome CDP gesture. Multiple commands can contribute to a single GTK paint. "
                "Timings describe browser canvas sampling, not phone hardware latency."
            ),
        )
    if args.rdp and args.swipe:
        manifest.update(
            schema=display_swipe.WHEEL_SCHEMA, rdp_wheel_commands=display_swipe.WHEEL_COMMANDS,
            rdp_wheel_gap_ms=display_swipe.WHEEL_GAP_MS,
            timing="Viewer command dispatch to first marker at or beyond the command index, 4 ms polling",
            limits_of_comparison=(
                f"Fixed RDP mouse wheel vs {contacts}-finger Chrome swipe. GTK scrolls one identical step "
                "per event. Native axis units differ. Count guest events, client commands and visible "
                "markers separately. No physical phone, RDP touch client or scanout timing."
            ),
        )
    if args.resume:
        if json.loads(marker.read_bytes()) != manifest:
            raise ValueError("source or conditions changed")
    else:
        write_json(marker, manifest)
    rows = []
    for i, case in enumerate(plan, 1):
        prior = sorted(target.glob(f"{i:03d}-*.json"))
        successes = [json.loads(p.read_bytes()) for p in prior if json.loads(p.read_bytes())["ok"]]
        if len(successes) > 1:
            raise ValueError("duplicate successful trial")
        if successes:
            verify_trial(successes[0], case, rdp=args.rdp, swipe=args.swipe)
            rows.append(successes[0])
            continue
        for attempt in range(len(prior)+1, len(prior)+5):
            status = wait_capacity(args.peer, args.admission_timeout)
            if source != touch_source():
                raise RuntimeError("source changed")
            name = f"{i:03d}-{case['orientation']}-{case['arm']}-{attempt}"
            row = dict(**case, at=datetime.now(timezone.utc).isoformat(), capacity=status, ok=False, case=name)
            print("begin", name, status, flush=True)
            try:
                if row["arm"] == "rdp":
                    measure_rdp(args.peer, archive, row, program, swipe=args.swipe)
                else:
                    measure(args.peer, archive, row, swipe=args.swipe)
                if args.rdp and not args.swipe:
                    row["dispatch_summary"] = pointer_samples(
                        row["events"], row["guest"]["inputs"]["pointer"], row["orientation"],
                    )
                if source != touch_source():
                    raise RuntimeError("source changed during trial")
                verify_trial({**row, "ok": True}, case, rdp=args.rdp, swipe=args.swipe)
                row["ok"] = True
            except Exception as exc:
                row["failure"] = f"{type(exc).__name__}: {str(exc)[:425]}"
            finally:
                write_json(target / (name + ".json"), row)
            if row["ok"]:
                rows.append(row)
                labels = ("marker_fps", "last_move_to_image_ms") if args.swipe else ("tap_ms", "scroll_ms")
                print("end", name, *(row["summary"][label] for label in labels), flush=True)
                break
            print("failed", row["failure"], row.get("admission"), flush=True)
            if not any(s.startswith(("deferred", "capacity limit reached")) for s in row.get("admission", [])):
                raise RuntimeError("incomplete trial " + name)
            time.sleep(3)
        else:
            raise RuntimeError("guest remained unavailable")
    versions = {r["chrome"] for r in rows if r["arm"] != "rdp"}
    if len(versions) != 1:
        raise ValueError("browser version changed")
    if args.swipe:
        scorer = display_swipe.compare_wheel if args.rdp else display_swipe.summarize
    else:
        scorer = compare_pointer if args.rdp else summary
    result = scorer(rows)
    files = sorted(target.glob("[0-9]*.json"))
    write_json(target / "complete.json", {
        **manifest, "chrome": versions.pop(), "summary": result,
        "cases": [r["case"] for r in rows], "failed": len(files)-len(rows),
        "raw_sha256": {p.name: digest(p) for p in files},
    })
    print("complete", result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--peer", default="svhome")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--native", type=Path)
    parser.add_argument("--codec", type=Path)
    parser.add_argument("--rounds", type=int, choices=(1, 2, 4), default=2)
    parser.add_argument("--admission-timeout", type=int, default=900)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--rdp", action="store_true", help="Use the local RDP control for the comparison arm")
    parser.add_argument("--swipe", action="store_true", help="Continuous swipe or RDP wheel sequence")
    parser.add_argument("--contacts", type=int, choices=(1, 2), default=2,
                        help="Number of Chrome contacts for --swipe (default: 2)")
    args = parser.parse_args()
    if args.contacts != 2 and not args.swipe:
        parser.error("--contacts 1 requires --swipe")
    if not 10 <= args.admission_timeout <= 900:
        parser.error("admission timeout must be 10..900 seconds")
    run(args)


if __name__ == "__main__":
    main()
