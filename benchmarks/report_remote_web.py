"""Validate four Chrome viewer logs from the same pinned view-only build.

No test pictures or desktop identifiers are collected. Counts from the relay,
the browser socket and the last observed draw describe different boundaries.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
from statistics import median

VIEWS = {(1440, 900): False, (1366, 768): False, (390, 844): True, (844, 390): True}
STEPS = ("open", "code", "video", "eco", "auto", "manual", "reconnect", "resume")
IN_PLACE = {"code", "video", "eco", "auto", "manual"}


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def nonnegative(value):
    return type(value) is int and value >= 0


def credits(log):
    entries = log["credit_audit"]
    check(len(entries) == log["connections"], "missing browser socket log")
    fields = ("packets", "covered", "acks", "cumulative_extra", "outstanding", "max_outstanding")
    for row in entries:
        check(not row["errors"] and all(nonnegative(row[k]) for k in fields), "invalid credit observation")
        check(row["packets"] == row["covered"] + row["outstanding"], "unaccounted received packets")
        check(row["covered"] == row["acks"] + row["cumulative_extra"], "invalid cumulative credits")
        check(row["outstanding"] <= row["max_outstanding"] <= 2, "credit overrun")
        check((row["packets"] == 0) == (row["last_seq"] is None), "missing last sequence")
        check((row["acks"] == 0) == (row["last_ack"] is None), "missing last credit")
        if row["acks"]:
            check((row["last_seq"] - row["last_ack"]) % 65536 == row["outstanding"], "credit tail mismatch")
    delta = log["transport_delta"]
    totals = {k: sum(r[k] for r in entries) for k in fields[:-1]}
    totals["max_outstanding"] = max(r["max_outstanding"] for r in entries)
    check(delta["video"] - totals["packets"] == log["relay_minus_received"], "upstream mismatch")
    check(totals["acks"] - delta["ack"] == log["sent_minus_relay_acks"], "credit mismatch")
    if "video_written" in delta:
        check(delta["video"] == delta["video_written"] + delta["video_unsent"], "write mismatch")
        check(delta["video_written"] - totals["packets"] == log["written_minus_received"], "receive mismatch")
    return totals


def validate(log):
    layout = log["layout"]
    size = layout["width"], layout["height"]
    check(size in VIEWS and VIEWS[size] is log["mobile_emulation"], "unexpected device")
    check(layout["inside"] and layout["scroll"] <= size[0] and layout["bottom"] <= size[1] + 1,
          "controls outside viewport")
    check(all(abs(log["fullscreen"][k] - v) < 3 for k, v in zip(("width", "height"), size)),
          "fullscreen dimensions")
    check(log["standby"] and not log["browser_errors"], "unverified build or browser error")
    check(set(log["client_packet_types"]) <= {17, 18, 20, 21, 24} and 20 in log["client_packet_types"],
          "unexpected outgoing control")
    check(log["mode_requests"] == [1, 0], "wrong Code transitions")
    delta = log["transport_delta"]
    check(all(nonnegative(v) for v in delta.values()), "invalid relay counters")
    check(delta["ack"] == log["acks_delta"] > 0 and delta["blocked"] == 0, "relay rejected frames")
    check(delta["mode_updates"] == 2 and delta["profile_updates"] == 3, "relay missed a transition")
    check(delta["mode_status"] == log["connections"] + 2, "mode fence count")
    steps = log["steps"]
    check(tuple(s["step"] for s in steps) == STEPS, "incomplete transitions")
    check(sum(s["attempts"] for s in steps) == log["connections"], "inconsistent connection count")
    for s in steps:
        duration = s["first_draw_observed_ms"]
        check(not s["errors"] and math.isfinite(duration) and duration > 0, "failed frame")
        check(s["received"] >= s["drawn"] > 0 and s["last_ack"] is not None, "unconfirmed draw")
        check(s["same_session"] is (s["step"] in IN_PLACE) and (s["attempts"] == 0) is s["same_session"],
              "unexpected reconnection")
        check(s["requested"] == ("tile" if s["step"] == "code" else "h264"), "wrong video mode")
        if s["step"] == "code":
            check(s["actual"] == "PNG 1:1", "missing exact Code surface")
        if s["step"] in {"eco", "manual"}:
            check(s["width"] <= 1280 and s["requested_width"] == 1280, "profile ceiling ignored")
    if "credit_audit" in log:
        credits(log)
    return size


def summarize(logs):
    check(len(logs) == len(VIEWS), "need four displays")
    check({validate(log) for log in logs} == set(VIEWS), "missing viewport")
    identity = ("browser", "peer", "source", "standby")
    check(len({tuple(log[k] for k in identity) for log in logs}) == 1, "mixed web previews")
    check(len({"credit_audit" in log for log in logs}) == 1, "mixed observer versions")
    counts = {}
    for log in logs:
        for key, value in log["transport_delta"].items():
            counts[key] = counts.get(key, 0) + value
    audit = None
    if "credit_audit" in logs[0]:
        items = [credits(log) for log in logs]
        audit = {k: (max if k == "max_outstanding" else sum)(a[k] for a in items) for k in items[0]}
    times = {}
    for i, name in enumerate(STEPS):
        values = [log["steps"][i]["first_draw_observed_ms"] for log in logs]
        times[name] = {"min": min(values), "median": round(median(values), 2), "max": max(values)}
    return {
        "schema": "chimera.preview-check.v1",
        **{k: logs[0][k] for k in identity},
        "transitions": sum(len(log["steps"]) for log in logs),
        "connections": sum(log["connections"] for log in logs),
        "relay": counts, "browser_credits": audit,
        "first_draw_observed_ms": times,
        "observations": logs,
        "limits": [
            "Chrome touch emulation, not a physical phone. No real-desktop input was sent.",
            "Timings include Playwright actions and polling every 75 ms.",
            "Upstream packets can be fetched during Close and credits can be cumulative.",
            "Sequence accounting does not measure physical monitor scan-out.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs=4, type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    raw = [p.read_bytes() for p in args.inputs]
    report = summarize([json.loads(data) for data in raw])
    report["input_sha256"] = [hashlib.sha256(data).hexdigest() for data in raw]
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")
    print(json.dumps({k: v for k, v in report.items() if k not in ("observations", "input_sha256")}))


if __name__ == "__main__":
    main()
