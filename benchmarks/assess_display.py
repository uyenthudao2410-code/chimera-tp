"""Summarize two verified desktop speed matrices and a separate RGB replay.

Run against the original directories, never a hand-edited winners table.
The findings are observations for the measured host, not a release approval.
"""
from __future__ import annotations

import argparse
from collections import Counter
import math
from pathlib import Path
from statistics import median

from .report_display_matrix import compare, paired_values, report, require, typing_intervals
from .run_display_matrix import digest, write_json

SCENES = ("s", "d", "v", "f")


def identity(data):
    # Quality readbacks are timed separately. A different renderer, transport,
    # source revision, client or CPU limit invalidates cross-run attribution.
    variable = {"rate", "seconds", "keys", "samples"}
    return {
        "conditions": {k: v for k, v in data["conditions"].items() if k not in variable},
        "source": data["source"],
        "chrome": data["chrome"],
    }


def frame_cost(data, scene, protocol):
    """Whole guest-session CPU, amortized over frames observed within the time limit."""
    values = []
    for record in data["records"]:
        if record["protocol"] != protocol or scene not in (record["mode"], "all"):
            continue
        fps = record["summary"]["motion"][record["mode"]]["fps"]
        frames = round(fps * data["conditions"]["seconds"])
        if frames == 0:
            return None
        values.append(record["resources"]["cpu_usec"] / 1000 / frames)
    return round(median(values), 3) if values else None


def describe_group(data, scene):
    group = data["results"][scene]
    scores = compare(group)
    require(scores == group["lower_or_faster_observed"], "inconsistent comparison")
    metrics = group["paired"]["metrics"]
    require(scores.keys() == metrics.keys(), "missing paired measure")
    web, rdp = (paired_values(group[p]) for p in ("web", "rdp"))
    counts = Counter(scores.values())
    tails = {}
    for metric in ("typing_ms", "motion_lag_ms"):
        a, b = (group[p][metric]["p99"] for p in ("web", "rdp"))
        require(all(isinstance(v, (int, float)) and math.isfinite(v) for v in (a, b)),
                "invalid tail latency")
        tails[metric] = "tie" if a == b else "web" if a < b else "rdp"
    order = group["paired"]["first_in_pair"]
    require(order.get("web", 0) == order.get("rdp", 0) and order.get("web", 0) > 0,
            "unbalanced observer order")
    for key, values in metrics.items():
        require(values["web"] + values["rdp"] + values["unresolved"] == sum(order.values()),
                "paired sample count mismatch")
    return {
        "observed": {k: counts[k] for k in ("web", "rdp", "tie")},
        "p99_leaders": tails,
        "observed_lead_including_p99": all(v == "web" for v in (*scores.values(), *tails.values())),
        "not_a_web_lead": {k: {"web": web[k], "rdp": rdp[k]} for k, v in scores.items() if v != "web"},
        "paired_not_unanimous": {
            k: {v: item[v] for v in ("web", "rdp", "unresolved")}
            for k, item in metrics.items() if item["rdp"] or item["unresolved"]
        },
        "typing_ranges_ms": typing_intervals(group),
        "per_client": {
            p: {
                "values": paired_values(group[p]),
                "typing_p99_ms": group[p]["typing_ms"]["p99"],
                "typing_jitter": group[p]["typing_jitter"],
                "movement_p99_ms": group[p]["motion_lag_ms"]["p99"],
                "effective_mbps": group[p]["effective_mbps"],
                "cpu_with_boot_s": group[p]["guest_cpu_including_boot_s_median"],
                "session_cpu_ms_per_observed_frame": frame_cost(data, scene, p),
                **{k: group[p][k] for k in ("trials", "verified_keys", "reset_losses", "text_exact",
                                          "final_exact", "painted", "observed_within_window")},
            }
            for p in ("web", "rdp")
        },
    }


def attempt_history(data):
    return {
        "valid": data["trials"],
        "failed_attempts": len(data["failed_attempts"]),
        "resumptions": len(data["resumed"]),
    }


def describe_speed(data):
    require(data["schema"] == "chimera.desktop-pair.v1", "expected a speed matrix")
    require(set(data["results"]) == {"all", *SCENES}, "need all four scenes")
    groups = {k: describe_group(data, k) for k in ("all", *SCENES)}
    by_scene = Counter()
    for scene in SCENES:
        by_scene.update(groups[scene]["observed"])
    return {
        **attempt_history(data),
        "by_scene_totals": dict(by_scene),
        "all_observed_metrics_lead": not groups["all"]["not_a_web_lead"],
        "aggregate_lead_including_p99": groups["all"]["observed_lead_including_p99"],
        "every_scene_leads_including_p99": all(groups[s]["observed_lead_including_p99"] for s in SCENES),
        "typing_intervals_all_earlier": all(
            v["earlier"] == "web" for v in groups["all"]["typing_ranges_ms"].values()
        ),
        "every_scene_metric_leads": not (by_scene["rdp"] or by_scene["tie"]),
        "every_pair_resolved_for_web": not groups["all"]["paired_not_unanimous"],
        "groups": groups,
    }


def assess(first, second, quality):
    require(first["schema"] == second["schema"] == "chimera.desktop-pair.v1", "expected speed runs")
    require(quality["schema"] == "chimera.desktop-motion-quality.v1", "expected separate quality run")
    require(identity(first) == identity(second) == identity(quality), "mixed build or measurement conditions")
    require({first["conditions"]["rate"], second["conditions"]["rate"]} == {30, 60}, "missing source rate")
    for key in ("seconds", "keys", "samples"):
        require(first["conditions"][key] == second["conditions"][key], "different speed workloads")
    require(first["trials"] == second["trials"], "different trial counts")
    require(set(quality["results"]) == set(SCENES), "incomplete quality results")
    motion = {}
    for scene in SCENES:
        pair = quality["results"][scene]
        require(all(pair[p]["distinct_in_trials"] > 0 for p in ("web", "rdp")), "unreadable scene")
        motion[scene] = {**pair, "lower_web_mae": pair["web"]["median_mae"] < pair["rdp"]["median_mae"]}
    return {
        "schema": "chimera.display-assessment.v1",
        "identity": identity(first),
        "speed": {str(run["conditions"]["rate"]): {
            **describe_speed(run), "seconds": run["conditions"]["seconds"], "keys": run["conditions"]["keys"],
        } for run in (first, second)},
        "moving_rgb": {**attempt_history(quality), "rate": quality["conditions"]["rate"], "scenes": motion},
        "limits": [
            "A lower or faster observed value can be inside timing uncertainty.",
            "The 15 metrics overlap. Counts are descriptive. P99 comparisons are separate.",
            "The broader lead requires strictly better observations for those 15 metrics and both P99s.",
            "Overlapping key timing intervals remain unresolved even if observed values differ.",
            "Pairs use nominal poll and one-frame resolution. Input ranges use actual event bounds.",
            "The per-frame number includes all post-ready guest CPU divided by in-window frames.",
            "Excess key delays are relative to per-direction session minima. Clock drift is assumed negligible.",
            "RDP is the Windows Microsoft control against GNOME Remote Desktop over SSH TCP.",
            "This is neither a physical scanout result nor a general comparison to all RDP deployments.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("speed30", type=Path)
    parser.add_argument("speed60", type=Path)
    parser.add_argument("quality", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    directories = (args.speed30, args.speed60, args.quality)
    documents = [report(folder) for folder in directories]
    require([item["conditions"]["rate"] for item in documents[:2]] == [30, 60], "speed order must be 30 then 60")
    data = assess(*documents)
    data["evidence"] = {
        folder.name: {"matrix": digest(folder / "matrix.json"), "completion": digest(folder / "complete.json")}
        for folder in directories
    }
    write_json(args.out, data)
    for rate, entry in data["speed"].items():
        print(rate, "Hz", entry["groups"]["all"]["observed"], "scene totals", entry["by_scene_totals"])
        for key, group in entry["groups"].items():
            if not group["observed_lead_including_p99"]:
                print(key, group["not_a_web_lead"], "P99", group["p99_leaders"])


if __name__ == "__main__":
    main()
