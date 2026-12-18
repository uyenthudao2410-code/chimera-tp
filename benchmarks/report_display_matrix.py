"""Audit a finished, counterbalanced RDP / Chrome display experiment.

Only paired, complete observations count. The wire events are checked again
instead of trusting summary fields. The report retains attempt counts, cold
starts, native dimensions and per-trial values so a slow run stays visible.
No credentials, host paths, clipboard contents or captured pictures are exported.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re
from statistics import median

from .display_analysis import dist, summarize
from .run_display_matrix import digest, write_json


def require(condition, label):
    if not condition:
        raise ValueError(label)


def read(path):
    return json.loads(path.read_bytes())


def validate(record, config):
    for key, value in config.items():
        require(record.get(key) == value, "mixed condition " + key)
    require(record.get("samples", 0) == config.get("samples", 0), "mixed motion sampling")
    require(record.get("web_input") == config.get("web_input"), "mixed web input mode")
    interval = config.get("poll_ms")
    require(record.get("poll_ms") == record["observer"].get("poll_ms") == interval
            and (interval is None or type(interval) is int and interval in (4, 8, 12)),
            "unverified marker interval")
    if interval is not None:
        for event in record["events"]:
            if event[1] == "frame" and event[5] is not None:
                require(math.isfinite(event[5]) and event[5] <= event[0], "invalid observation bound")
    require(bool(config.get("samples")) == ("motion_quality" in record), "unexpected motion observer")
    require(record.get("ok") and not record.get("trace") and record["guest_exit"] == 0
            and "timing" not in record["guest"] and "trace" not in record["guest"]["resources"],
            "incomplete or instrumented run")
    require(record["errors"] == [] and not record["observer"].get("exit_code"), "observer failure")
    require(len(record["modes"]) == 1 and record["modes"] in "sdvf", "require isolated motions")
    require(record["protocol"] in ("web", "rdp"), "unknown protocol")
    if record["protocol"] == "rdp":
        renderer = config.get("rdp_renderer")
        confirmed = [e[2] for e in record["events"] if e[1] == "renderer"]
        if renderer is not None or confirmed:
            require(renderer in ("default", "software") and confirmed == [renderer],
                    "unverified RDP presentation mode")
    require(summarize(record) == record["summary"], "inconsistent measured events")
    require(record["rx"] >= record["phases"]["finish"][0], "broken receive counter")
    require(record["tx"] >= record["phases"]["finish"][1], "broken send counter")
    for name in ("quality", "final_quality"):
        q = record[name]
        same = q["source_sha256"] == q["received_sha256"]
        require(same == q["exact_rgb"] == (q["psnr_db"] is None), "pixel identity mismatch")
        require((same and q["mean_absolute_error"] == 0) or
                (not same and 0 <= q["mean_absolute_error"] <= 255 and math.isfinite(q["psnr_db"])),
                "invalid pixel quality")
    if record["protocol"] == "web":
        require(record["observer"]["viewer"]["errors"] == 0, "decoder errors")
    mode = record["modes"]
    motion = record["summary"]["motion"][mode]
    require(motion["source_paints"] >= motion["unique"], "more frames than source")
    require(motion["unique"] == motion["native"], "unexpected resolution reduction")
    resources = record["guest"]["resources"]
    for k in ("standby", "tree_sha256"):
        require(resources.get(k) == record.get(k) == config.get(k), "unverified runtime " + k)
    pin = config.get("standby")
    tree = config.get("tree_sha256")
    if pin is not None or tree is not None:
        digests = (tree, config.get("capture_sha256"), config.get("codec_sha256"))
        require(isinstance(pin, list) and len(pin) == 2
                and isinstance(pin[0], str) and re.fullmatch("[A-Za-z0-9_-]{1,100}", pin[0])
                and all(isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v)
                        for v in (*digests, pin[1])), "incomplete standby receipts")
    startup = config.get("guest_start")
    if startup is not None or "guest_start" in resources:
        require(startup in ("cold", "quiet") and startup == resources.get("guest_start")
                and resources.get("boot_cpu_usec", 0) > 0, "unverified guest startup")
        require((startup == "quiet") == ("quiet" in resources), "unexpected CPU plateau")
        if startup == "quiet":
            quiet = resources["quiet"]
            cpu = quiet.get("cpu_permille", [])
            require(quiet.get("elapsed_ns", 0) >= 600_000_000 and len(cpu) == 3
                    and all(0 <= n <= 150 for n in cpu), "unverified CPU plateau")
    limits = config.get("guest_limits")
    require(limits == resources.get("limits"), "inconsistent cgroup limits")
    # Older, already frozen comparisons used 1088 MiB. Their counters did
    # not include a second readback of the effective cgroup configuration.
    memory, tasks = 1088, 122
    if limits is not None:
        memory, tasks = limits["memory_mib"], limits["tasks"]
        require(0 < memory <= 1088 and 0 < tasks <= 122 and 0 < limits["memory_high_mib"] < memory
                and limits["cpu_quota_pct"] == 100 and limits["swap_bytes"] == 0, "unbounded guest")
    require(0 < resources["peak_bytes"] <= memory * 1024 * 1024, "guest memory exceeded")
    require(0 < resources["peak_tasks"] <= tasks, "task limit exceeded")


def observations(rows):
    times, lower, motion = [], [], []
    for row in rows:
        last = None
        mode = row["modes"]
        start_code = 0xa000 | (("sdvf".index(mode) + 1) << 10)
        for e in row["events"]:
            if e[1] == "key":
                last = e
            elif e[1] == "frame" and last:
                if last[2] == "a":
                    times.append(e[0] - last[0])
                    lower.append(max(0, (e[5] or 0) - last[0]))
                elif last[2] == mode:
                    motion.append(e[0] - last[0] - (e[2] - start_code) * 1000 / row["rate"])
    return dist(times), dist(lower), dist(motion)


def opening_phases(row):
    """Report each client's own connection milestone without equating the APIs."""
    events = row["events"]
    connected = [(index, event[0]) for index, event in enumerate(events) if event[1] == "connected"]
    if not connected:
        return None
    idx, first = next((index, event[0]) for index, event in enumerate(events) if event[1] == "frame")
    pos, when = connected[0]
    require(len(connected) == 1 and pos < idx and 0 <= when <= first, "invalid connection chronology")
    return {"connected_ms": round(when, 2), "connected_to_frame_ms": round(first - when, 2)}


def typing_jitter(rows):
    """Separate excess waits either side of the remote key callback.

    Absolute clock origins differ. Restrict subtraction to elapsed times
    within each short trial. Assume no material clock drift during its keys.
    Each direction has its own minimum, possibly from two different keys.
    These are excess times, not an estimate of absolute one-way latency.
    """
    before, after = [], []
    slow = early = 0
    for row in rows:
        sent = [e[0] for e in row["events"] if e[1:3] == ["key", "a"]]
        shown = [e[0] for e in row["events"] if e[1] == "frame" and 0xa000 < e[2] < 0xa400]
        app = [stamp for key, stamp in row["guest"]["inputs"]["keys"] if key == "a"]
        require(len(sent) == len(app) == len(shown) == row["keys"] > 0, "invalid typing key count")
        require(all(type(t) is int and t >= 0 for t in app)
                and all(a < b for a, b in zip(app, app[1:])), "invalid guest input time")
        forward = [(t - app[0]) / 1e6 - (start - sent[0]) for t, start in zip(app, sent)]
        back = [(end - shown[0]) - (t - app[0]) / 1e6 for t, end in zip(app, shown)]
        fastest_in, fastest_out = min(forward), min(back)
        for a, b, start, end in zip(forward, back, sent, shown, strict=True):
            before.append(a - fastest_in)
            after.append(b - fastest_out)
            if end - start > 100:
                slow += 1
                early += int(before[-1] > (end - start) * .5)
    return {
        "to_app_excess_ms": dist(before), "after_app_excess_ms": dist(after),
        "over_100_ms": slow, "over_100_ms_mostly_before_app": early,
    }


def summarize_group(rows):
    times, lower, lag = observations(rows)
    summary = [row["summary"] for row in rows]
    milestones = [opening_phases(row) for row in rows]
    motion = [s["motion"][r["modes"]] for r, s in zip(rows, summary)]
    resources = [r["guest"]["resources"] for r in rows]
    seconds = sum(r["seconds"] for r in rows)
    frames = sum(m["unique"] for m in motion)
    within = sum(round(m["fps"] * row["seconds"]) for m, row in zip(motion, rows))
    total_keys = sum(row["keys"] for row in rows)
    dispatch = []
    for row in rows:
        if row["protocol"] == "web" and row.get("web_input"):
            events = (event for event in row["events"] if event[1] == "key")
            for event, packet in zip(events, row["observer"]["key_packets"], strict=True):
                if event[2] == "a":
                    dispatch.append(packet[0] - event[0])
    return {
        "trials": len(rows),
        "verified_keys": total_keys,
        **({"typing_dispatch_ms": dist(dispatch)} if dispatch else {}),
        "reset_losses": sum(not s["first_reset_received"] for s in summary),
        "open_ms": dist([s["open_ms"] for s in summary]),
        "open_phases": ({key: dist([entry[key] for entry in milestones])
                         for key in milestones[0]} if all(milestones) else None),
        "open_bytes_median": median(s["open_bytes"] for s in summary),
        "typing_ms": times, "typing_lower_ms": lower,
        "typing_jitter": typing_jitter(rows),
        "typing_bytes_per_key": round(sum(s["typing_down_bytes"] for s in summary) / total_keys, 1),
        "motion_fps": round(within / seconds, 3),
        "painted": sum(m["source_paints"] for m in motion),
        "observed_per_paint_pct": round(100 * frames / sum(m["source_paints"] for m in motion), 2),
        "first_input_ms": dist([s["first_input_ms"] for s in summary]),
        "observed": frames, "observed_within_window": within,
        "motion_lag_ms": lag,
        "last_lag_ms": dist([m["last_ms"] for m in motion]),
        "motion_down_bytes_median": median(m["down_bytes"] for m in motion),
        "effective_mbps": round(sum(m["down_bytes"] for m in motion) * 8 / seconds / 1e6, 3),
        "total_down_bytes_median": median(s["total_down_bytes"] for s in summary),
        "total_up_bytes_median": median(s["total_up_bytes"] for s in summary),
        "text_exact": sum(r["quality"]["exact_rgb"] for r in rows),
        "final_exact": sum(r["final_quality"]["exact_rgb"] for r in rows),
        "final_mae_median": round(median(r["final_quality"]["mean_absolute_error"] for r in rows), 5),
        "guest_cpu_s_median": round(median(r["cpu_usec"] for r in resources) / 1e6, 3),
        "guest_peak_mib": round(max(r["peak_bytes"] for r in resources) / 1048576, 2),
        "guest_cpu_including_boot_s_median": (
            round(median(r["boot_cpu_usec"] + r["cpu_usec"] for r in resources) / 1e6, 3)
            if all("boot_cpu_usec" in r for r in resources) else None
        ),
        "guest_throttled_s_median": (
            round(median(r["throttled_usec"] for r in resources) / 1e6, 3)
            if all("throttled_usec" in r for r in resources) else None
        ),
    }


def paired_values(stats):
    return {
        "open": stats["open_ms"]["p50"], "open_bytes": stats["open_bytes_median"],
        "typing_p50": stats["typing_ms"]["p50"], "typing_p95": stats["typing_ms"]["p95"],
        "typing_bytes": stats["typing_bytes_per_key"], "fps": stats["motion_fps"],
        "lag_p50": stats["motion_lag_ms"]["p50"], "lag_p95": stats["motion_lag_ms"]["p95"],
        "last_lag_p95": stats["last_lag_ms"]["p95"],
        "motion_bytes": stats["motion_down_bytes_median"],
        "down": stats["total_down_bytes_median"], "up": stats["total_up_bytes_median"],
        "final_mae": stats["final_mae_median"], "cpu": stats["guest_cpu_s_median"],
        "memory": stats["guest_peak_mib"],
    }


def compare(groups):
    web, rdp = (paired_values(groups[proto]) for proto in ("web", "rdp"))
    results = {}
    for k, a in web.items():
        b = rdp[k]
        better = a > b if k == "fps" else a < b
        results[k] = "tie" if a == b else "web" if better else "rdp"
    return results


def paired_observations(pairs):
    """Keep order effects visible instead of treating adjacent frames as independent trials.

    For screen timing use the declared interval (12 ms on legacy recordings). A one-frame
    difference in the test window can also result from a boundary crossing.
    Classify these as unresolved. These are resolution checks, not CIs.
    """
    per_metric = defaultdict(list)
    first = Counter()
    for (cycle, mode), pair in pairs:
        first[next(iter(pair))] += 1
        web, rdp = (paired_values(summarize_group([pair[proto]])) for proto in ("web", "rdp"))
        for field, value in web.items():
            other = rdp[field]
            delta = (value - other) if field == "fps" else (other - value)
            resolution = 0
            if field in {"open", "typing_p50", "typing_p95", "lag_p50", "lag_p95", "last_lag_p95"}:
                resolution = pair["web"].get("poll_ms", 12)
            elif field == "fps":
                resolution = 1 / pair["web"]["seconds"] + 0.001
            state = "unresolved" if abs(delta) <= resolution else ("web" if delta > 0 else "rdp")
            per_metric[field].append((delta, state, 100 * delta / other if other else None))
    result = {}
    for field, samples in per_metric.items():
        counts = Counter(state for _, state, _ in samples)
        changes = [ratio for _, _, ratio in samples if ratio is not None]
        result[field] = {
            "median_improvement": round(median(value for value, _, _ in samples), 5),
            "median_improvement_pct": round(median(changes), 2) if len(changes) == len(samples) else None,
            "web": counts["web"], "rdp": counts["rdp"], "unresolved": counts["unresolved"],
        }
    return {"first_in_pair": dict(first), "metrics": result}


def typing_intervals(groups):
    """Compare observations without subtracting a nominal polling delay.

    The lower endpoint uses packet arrival in Chrome and the beginning of
    the last unchanged read in mstscax. The upper endpoint is the first
    verified readback. A missing lower timestamp is conservative (zero).
    """
    result = {}
    for percentile in ("p50", "p95", "p99"):
        bounds = {
            name: [groups[name]["typing_lower_ms"][percentile], groups[name]["typing_ms"][percentile]]
            for name in ("web", "rdp")
        }
        web, rdp = bounds["web"], bounds["rdp"]
        require(0 <= web[0] <= web[1] and 0 <= rdp[0] <= rdp[1], "invalid typing bounds")
        separation = "web" if web[1] < rdp[0] else "rdp" if rdp[1] < web[0] else "overlap"
        result[percentile] = {**bounds, "earlier": separation}
    return result


def sampled_quality(record, expected_count):
    data = record["motion_quality"]
    require(len(data["samples"]) == expected_count, "wrong number of motion samples")
    require(data["verified_final_source_sha256"] == record["final_quality"]["source_sha256"],
            "reference changed between replay and capture")
    active = []
    seen = set()
    for sample in data["samples"]:
        require(math.isfinite(sample["sample_ms"]) and sample["sample_ms"] >= 0, "invalid sample time")
        state = sample["state"]
        require(state in {"moving", "repeat", "previous_scene", "already_stopped", "unreadable"},
                "invalid motion state")
        if state not in {"moving", "repeat"}:
            continue
        seq = sample["sequence"]
        require(sample["mode"] == 1 + "sdvf".index(record["modes"])
                and 0 <= seq < record["rate"] * record["seconds"], "wrong motion marker")
        require((state == "repeat") == (seq in seen), "unverified repeats")
        seen.add(seq)
        q = sample["quality"]
        require((q["received_sha256"] == q["source_sha256"]) == q["exact_rgb"] == (q["psnr_db"] is None),
                "invalid moving-frame identity")
        require(0 <= q["mean_absolute_error"] <= 255
                and (q["psnr_db"] is None or math.isfinite(q["psnr_db"])), "invalid moving-frame quality")
        if state == "moving":
            active.append(q)
    require(active and len(active) == data["distinct"], "unverified sample count")
    require(data["exact"] == sum(x["exact_rgb"] for x in active), "unverified exact count")
    require(data["median_mae"] == round(median(x["mean_absolute_error"] for x in active), 5),
            "inconsistent moving error")
    return active


def quality_groups(rows, count):
    groups = {}
    sources = {}
    for mode in sorted({r["modes"] for r in rows}):
        pair = {}
        for proto in ("web", "rdp"):
            trials = [r for r in rows if (r["modes"], r["protocol"]) == (mode, proto)]
            frames = []
            states = Counter()
            for trial in trials:
                frames.extend(sampled_quality(trial, count))
                qa = trial["motion_quality"]
                for sample in qa["samples"]:
                    states[sample["state"]] += 1
                    if "quality" in sample:
                        key = mode, sample["sequence"]
                        src = sample["quality"]["source_sha256"]
                        require(sources.setdefault(key, src) == src, "different motion source pixels")
            lossy = [x["psnr_db"] for x in frames if x["psnr_db"] is not None]
            pair[proto] = {
                "states": dict(states), "samples": len(trials) * count,
                "distinct_in_trials": len(frames), "exact": sum(x["exact_rgb"] for x in frames),
                "median_mae": round(median(x["mean_absolute_error"] for x in frames), 5),
                "worst_mae": max(x["mean_absolute_error"] for x in frames),
                "median_nonexact_psnr_db": round(median(lossy), 2) if lossy else None,
            }
        groups[mode] = pair
    return groups


def report(directory):
    matrix = read(directory / "matrix.json")
    schedule = matrix["schedule"]
    require(schedule and len(schedule) % 2 == 0, "incomplete schedule")
    cases = read(directory / "complete.json")["cases"]
    require(len(cases) == len(set(cases)) == len(schedule), "trial count mismatch")
    trial_records = {}
    failures = []
    for file in sorted(directory.glob("[0-9]*.json")):
        row = read(file)
        require(row["case"] == file.stem, "unexpected case name")
        if row["ok"]:
            validate(row, matrix["conditions"])
            trial_records[file.stem] = row
        else:
            failures.append({"case": file.stem, "sha256": digest(file),
                             "deferred": [s for s in row.get("admission", []) + row.get("diagnostic", [])
                                          if s.startswith(("deferred", "capacity limit reached"))],
                             "exception": row.get("failure", "").split(":")[0]})
    require(set(cases) == set(trial_records), "missing or unlisted success")
    pairs = defaultdict(dict)
    records = []
    counts = Counter()
    rows = [trial_records[key] for key in cases]
    for case, details, row in zip(cases, schedule, rows):
        key = row["cycle"], row["modes"]
        proto = row["protocol"]
        require([*key, proto] == details and proto not in pairs[key], "unexpected trial order")
        pairs[key][proto] = row
        counts[proto] += 1
        records.append({
            "case": case, "sha256": digest(directory / (case + ".json")), "at": row["at"],
            "protocol": proto, "mode": key[1], "cycle": key[0], "capacity": row["capacity"],
            "summary": row["summary"], "resources": row["guest"]["resources"],
            "open_phases": opening_phases(row),
            "quality": row["quality"], "final_quality": row["final_quality"],
        })
    for pair in pairs.values():
        require(set(pair) == {"web", "rdp"}, "unpaired trial")
        for name in ("quality", "final_quality"):
            require(pair["web"][name]["source_sha256"] == pair["rdp"][name]["source_sha256"],
                    "different source images")
    resumed = []
    for path in sorted(directory.glob("resume-*/resumed.json")):
        revision = read(path)
        require(revision["schedule"] == schedule and revision["conditions"] == matrix["conditions"],
                "resume conditions changed")
        before, after = matrix["source"], revision["source"]
        changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
        require(changed <= {"benchmarks/run_display_matrix.py"}, "measured code changed on resume")
        resumed.append({"sha256": digest(path), "runner_sha256": after.get("benchmarks/run_display_matrix.py")})
    sample_count = matrix["conditions"].get("samples", 0)
    comparison = {}
    interval = matrix["conditions"].get("poll_ms", 12)
    if sample_count:
        groups = quality_groups(rows, sample_count)
        for record, row in zip(records, rows):
            record["motion_quality"] = row["motion_quality"]
            record.pop("summary")
        return {
            "schema": "chimera.desktop-motion-quality.v1", "conditions": matrix["conditions"],
            "resumed": resumed,
            "source": matrix["source"], "trials": dict(counts), "failed_attempts": failures,
            "chrome": sorted({r["chrome"] for r in rows if r["protocol"] == "web"}),
            "results": groups, "records": records,
            "scope": [
                "Full PNG readbacks perturb timing. No speed comparisons from these samples.",
                "Each valid marker selects its own synthetic source. The final reference must match the guest.",
                "All attempts are counted. RGB summaries exclude repeats and non-moving or unreadable samples.",
                "Source sequences seen by the two viewers may differ. Results describe the sampled pictures only.",
            ],
        }
    for mode in sorted({r["modes"] for r in rows}) + ["all"]:
        groups = {
            proto: summarize_group([r for r in rows if r["protocol"] == proto
                                    and mode in (r["modes"], "all")])
            for proto in ("web", "rdp")
        }
        relevant = [(key, pair) for key, pair in pairs.items() if mode in ("all", key[1])]
        comparison[mode] = {
            **groups, "lower_or_faster_observed": compare(groups),
            "paired": paired_observations(relevant),
            **({"typing_intervals_ms": typing_intervals(groups)} if "poll_ms" in matrix["conditions"] else {}),
        }
    return {
        "schema": "chimera.desktop-pair.v1", "resumed": resumed,
        "conditions": matrix["conditions"], "source": matrix["source"],
        "chrome": sorted({row["chrome"] for row in rows if row["protocol"] == "web"}),
        "trials": dict(counts), "failed_attempts": failures, "results": comparison, "records": records,
        "scope": [
            "Microsoft mstscax against GNOME Remote Desktop and Chrome against Chimera WebSocket on one Linux peer.",
            "Isolated 1366x768 Wayland, one CPU quota, same SSH tunnel type, no UDP transport.",
            "Nominal frame schedule to observed pixels includes compositor delays and missed paints.",
            "WebSocket open and ActiveX OnConnected denote different internal connection milestones.",
            f"Nominal software observation interval {interval} ms. Different read APIs. No physical scanout.",
            "Typing upper observations include sampling. Lower bounds use distinct events for the two clients.",
            ("Chrome input starts at a trusted DOM keydown and validates type_text at the socket."
             if matrix["conditions"].get("web_input") == "keyboard" else
             "Chrome uses a direct hotkey adapter. Timing excludes keyboard handling by the UI."),
            "Wire counters include startup and repairs. Motion Mbps divides motion bytes including rest by active time.",
            "PSNR and RGB cover the initial text crop and the complete final frame after settling, not moving imagery.",
            "CPU and peak include the private GNOME guest, applications and codec, not a resident daemon.",
            "Winners are descriptive for this sample. Differences inside sampling jitter do not establish superiority.",
            "Paired changes are positive for improvement in Chrome. Percentages use each paired RDP value.",
            f"Unresolved includes times within {interval} ms and FPS within one frame per trial.",
            "Typing bounds use arrival or a prior negative read and the first verified readback.",
            "Jitter measures excess over each direction's per-session minimum, assuming negligible clock drift.",
            "Mostly before app means forward excess alone exceeds half the observed key-to-pixel time.",
            "Timing resolution, interval overlap and order counts are descriptive, not significance tests.",
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data = report(args.directory)
    write_json(args.out, data)
    print(json.dumps({k: v.get("lower_or_faster_observed", v) for k, v in data["results"].items()}))
