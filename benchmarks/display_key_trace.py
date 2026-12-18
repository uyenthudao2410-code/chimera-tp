"""Attribute keyboard echo latency without synchronizing the two host clocks.

Uninstrumented trials give the relative displacement of the GTK timestamp
within a keystroke, centered independently within each session. Instrumented
trials additionally bind each command to one paint, patch and socket write.
Keep this out of the head-to-head scoreboard: tracing adds overhead.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from statistics import median

from .display_analysis import dist, summarize
from .run_display_matrix import digest, write_json


def _stages(row):
    trace = row["guest"]["timing"]
    if any(not math.isfinite(t) or t < 0 for t, _, _ in trace) or any(
        x[0] > y[0] for x, y in zip(trace, trace[1:])
    ):
        raise ValueError("invalid guest clock")
    # The ordered trace can overflow during the following motion test.
    # A gap outside the measured prefix does not affect keystrokes.
    starts = [i for i, (_, label, _) in enumerate(trace) if label == "ingress"]
    n = row["keys"]
    if len(starts) < n + 2 or any(k == "omitted" for _, k, _ in trace[:starts[n + 1]]):
        raise ValueError("incomplete keyboard trace")
    times = {}
    for index in range(1, n + 1):
        records = trace[starts[index]:starts[index + 1]]

        def one(name):
            matches = [(t, v) for t, k, v in records if k == name]
            if len(matches) != 1:
                raise ValueError(f"expected one {name} for key {index}")
            return matches[0]

        ingress = records[0][0]
        read, _ = one("input")
        dispatch, _ = one("dispatch")
        done, errors = one("dispatched")
        app, _ = one("app")
        paint, _ = one("paint")
        write, size = one("patch")
        bridge, payload = one("bridge")
        sent, message = one("sent")
        if (errors or done < dispatch or size <= 0 or size != payload
                or message - size != (2 if size < 126 else 4 if size < 65536 else 10)
                or any(k in ("video", "send-error") for _, k, _ in records)):
            raise ValueError("inconsistent dispatch or patch envelope")
        samples = [t for t, label, _ in records if label == "sample" and paint <= t <= write]
        if not samples:
            raise ValueError("no capture after paint")
        stages = {
            "ingress_to_input": read - ingress,
            "input_to_dispatch": dispatch - read,
            "dispatch_to_gtk": app - dispatch,
            "gtk_to_paint": paint - app,
            "paint_to_capture": samples[-1] - paint,
            "capture_to_patch": write - samples[-1],
            "patch_to_bridge": bridge - write,
            "bridge_to_send": sent - bridge,
            "guest_total": sent - ingress,
        }
        if min(stages.values()) < 0:
            raise ValueError("guest pipeline out of order")
        times[index] = app, stages
    return times


def _probe_log(row, sent, frames):
    """Relate ordered pings to keys without aligning guest and browser clocks."""
    log = row["observer"].get("probe_log")
    if log is None:
        return None  # Historical sessions lack the per-packet log.
    if not isinstance(log, list) or len(log) > 512:
        raise ValueError("invalid probe log")
    prev_send = prev_reply = -1
    pending = False
    for item in log:
        if not isinstance(item, list) or len(item) != 3:
            raise ValueError("invalid probe row")
        start, size, reply = item
        if (type(start) not in (int, float) or not math.isfinite(start) or start < 0
                or start <= prev_send or type(size) is not int or not 9 <= size <= 2048):
            raise ValueError("invalid probe packet")
        if reply is None:
            pending = True
        elif (pending or type(reply) not in (int, float) or not math.isfinite(reply)
              or reply < start or reply < prev_reply):
            raise ValueError("invalid probe echo")
        else:
            prev_reply = reply
        prev_send = start

    # A trace can be compacted *after* the keyboard portion of the run.
    # Keep the same ordered prefix for each half of the duplex stream.
    pings, pongs, inputs = [], [], []
    if row["trace"]:
        for t, label, size in row["guest"]["timing"]:
            if label == "omitted":
                break
            if label == "ingress":
                inputs.append(t)
            elif label == "ping":
                if len(pings) >= len(log) or log[len(pings)][1] != size:
                    raise ValueError("probe evidence differs")
                pings.append(t)
            elif label == "pong":
                if size != 9 or len(pongs) >= len(pings) or pings[len(pongs)] > t:
                    raise ValueError("unmatched guest probe reply")
                pongs.append(t)

    result = []
    for index, (key, image) in enumerate(zip(sent, frames, strict=True), 1):
        probes = []
        for j, (start, size, reply) in enumerate(log):
            if not key <= start < image[5]:
                continue
            probe = {
                "bytes": size, "after_send_ms": round(start - key, 3),
                "rtt_ms": None if reply is None else round(reply - start, 3),
                "echo_before_image": reply is not None and reply < image[5],
            }
            if row["trace"]:
                if j >= len(pings) or not inputs[index] <= pings[j] <= inputs[index + 1]:
                    raise ValueError("missing probe in the keyboard trace")
                probe["after_ingress_ms"] = round(pings[j] - inputs[index], 3)
                if j < len(pongs):
                    probe["guest_echo_ms"] = round(pongs[j] - pings[j], 3)
            probes.append(probe)
        result.append(probes)
    return result


def timeline(row):
    """Return measured durations and relative, signed deviations in ms."""
    if (not row["ok"] or row["guest_exit"] != 0 or row["errors"]
            or row["protocol"] != "web" or row["web_input"] != "keyboard"
            or row["observer"]["viewer"]["errors"] or row["keys"] < 2
            or summarize(row) != row["summary"]):
        raise ValueError("expected a valid browser keyboard trial")
    events = row["events"]
    starts = [e[0] for e in events if e[1:3] == ["key", "a"]]
    sent = [t for t, _, key in row["observer"]["key_packets"] if key == "a"]
    gtk = [t for key, t in row["guest"]["inputs"]["keys"] if key == "a"]
    if any(type(t) is not int or t < 0 for t in gtk) or any(b <= a for a, b in zip(gtk, gtk[1:])):
        raise ValueError("invalid GTK timestamps")
    frames = [e for e in events if e[1] == "frame" and 0xa000 < e[2] <= 0xa000 + row["keys"]]
    if any(len(v) != row["keys"] for v in (starts, sent, gtk, frames)):
        raise ValueError("incomplete key sequence")
    stamps = _stages(row) if row["trace"] else {}
    probes = _probe_log(row, sent, frames)
    records = []
    for i, (start, send, app, image) in enumerate(zip(starts, sent, gtk, frames, strict=True), 1):
        read, receive = image[0], image[5]
        if (image[2] != 0xa000 + i or receive is None or not start <= send <= receive <= read
                or not all(math.isfinite(x) for x in (start, send, receive, read))):
            raise ValueError("invalid client timestamps")
        elapsed_gtk = (app - gtk[0]) / 1e6
        elapsed_send = send - sent[0]
        elapsed_receive = receive - frames[0][5]
        ms = {
            "keyboard_to_packet": send - start,
            "packet_to_receive": receive - send,
            "receive_to_marker": read - receive,
            "total": read - start,
        }
        if stamps:
            guest_app, details = stamps[i]
            if abs(guest_app - stamps[1][0] - elapsed_gtk) > .011:
                raise ValueError("GTK trace and event log differ")
            residual = ms["packet_to_receive"] - details["guest_total"]
            if residual < -1:
                raise ValueError("impossible guest interval")
            ms.update(details)
            # A send completion can follow the first received byte.
            # Preserve the signed residual even for sub-ms observations.
            ms["outside_guest"] = residual
        records.append({
            "key": i, "ms": ms,
            **({"probes": probes[i - 1]} if probes is not None else {}),
            "packet_to_gtk_delta": elapsed_gtk - elapsed_send,
            "gtk_to_receive_delta": elapsed_receive - elapsed_gtk,
        })
    for label in ("packet_to_gtk_delta", "gtk_to_receive_delta"):
        base = median(r[label] for r in records)
        for rec in records:
            rec[label] = round(rec[label] - base, 3)
    for rec in records:
        rec["ms"] = {k: round(v, 3) for k, v in rec["ms"].items()}
    return records


def analyze(files):
    samples = []
    hashes = {}
    config = None
    for path in sorted(files):
        row = json.loads(path.read_bytes())
        group = {k: row[k] for k in ("bundle_sha256", "trace", "chrome", "poll_ms", "guest_start", "rate")}
        group["probe_log"] = "probe_log" in row["observer"]
        if config is None:
            config = group
        sha = digest(path)
        if group != config or path.name in hashes or sha in hashes.values():
            raise ValueError("mixed sources or duplicate trial")
        hashes[path.name] = sha
        samples.extend(dict(file=path.name, **r) for r in timeline(row))
    if not samples:
        raise ValueError("no observations")
    summary = {}
    for k in samples[0]["ms"]:
        values = [r["ms"][k] for r in samples]
        if k == "outside_guest":
            summary[k] = {"min": min(values), "p50": round(median(values), 3), "max": max(values)}
        else:
            summary[k] = dist(values)
    return {
        "schema": "chimera.display.keyboard.v1",
        "scope": "Synthetic keys. Browser keydown to readable GTK marker. Deltas are signed ms "
                 "relative to each session median, assuming low clock drift. No physical scanout.",
        "config": config, "raw_sha256": hashes, "ms": summary,
        "keys_with_ping_before_image": (
            sum(bool(r["probes"]) for r in samples) if config["probe_log"] else None
        ),
        "slowest": sorted(samples, key=lambda r: -r["ms"]["total"])[:12],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = analyze(args.files)
    write_json(args.out, result)
    print(json.dumps(result["ms"]))


if __name__ == "__main__":
    main()
