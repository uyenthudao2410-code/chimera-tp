"""Recompute finger travel from signed deltas and GTK paint markers.

Each --group takes a label, a frozen source tree, the hash of the Linux
bundle used in that test, then all successful and failed raw JSON paths.
Different products can use different observers. Never combine timing samples
across products, widget versions or scrolling profiles.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
from math import isfinite
from pathlib import Path
import re

from .bench_display_touch import touch_source
from .bench_display_travel import VECTORS, score
from .display_analysis import dist
from .display_pointer import SIZES
from .run_display_matrix import digest, write_json


def checksum(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("missing or invalid SHA-256")
    return value


def validate_sources(root: Path, sources, legacy: bool):
    # Only open known paths. Do not evaluate code in a baseline checkout.
    paths = set(touch_source()) | {"benchmarks/bench_display_travel.py"}
    if legacy:
        paths -= {"benchmarks/bench_display_touch.py", "benchmarks/display_pointer.py",
                  "benchmarks/display_swipe.py"}
    if set(sources) != paths:
        raise ValueError("unexpected source manifest")
    resolved = root.resolve(strict=True)
    for name in sorted(paths):
        path = root / name
        if (not path.resolve(strict=True).is_relative_to(resolved)
                or path.is_symlink() or digest(path) != checksum(sources[name])):
            raise ValueError("source mismatch for " + name)


def check_run(row):
    drags = score(row)
    if drags != row["drags"] or tuple(d["drag_css"] for d in drags) != VECTORS:
        raise ValueError("stored travel results do not match raw evidence")
    if row["schema"] != 1 or not row["admission"][0].startswith("admission ok"):
        raise ValueError("unknown schema or guest admission")
    view = row["viewer"]["viewer"]
    resources = row["guest"]["resources"]
    if (not view["received"] or view["errors"] or view["drawn"] <= 0
            or view["drawn"] + view["dropped"] != view["received"]
            or view["lastAck"] != view["received"] or view["queue"]
            or [view["width"], view["height"]] != [1366, 768]):
        raise ValueError("unaccounted image or display error")
    counters = [resources["cpu_usec"], resources["peak_bytes"], row["rx"], row["tx"]]
    if any(type(n) is not int or n <= 0 for n in counters):
        raise ValueError("missing resource or byte count")
    if resources["peak_bytes"] > resources["limits"]["memory_mib"] * 1048576:
        raise ValueError("guest memory limit exceeded")
    if row["orientation"] not in SIZES:
        raise ValueError("invalid orientation")
    width, height = SIZES[row["orientation"]]
    x, y = row["origin"]
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError("touch origin lies outside the viewport")
    trace = row["guest"]["inputs"]["travel"]
    counts = Counter(r[0] for r in trace)
    events = Counter(e[1] for e in row["events"])
    if events["touchmove"] != sum(abs(v) // 4 for v in VECTORS):
        raise ValueError("incomplete fixed-step finger path")
    version = next((r[2:] for r in trace if r[0] == "gtk"), None)
    if version is not None and any(int(n) != n or n < 0 for n in version):
        raise ValueError("invalid GTK version")
    axis = [r for r in trace if r[0] == "axis"]
    if not axis or any(not isfinite(e[3]) or e[2] != 0 for e in axis):
        raise ValueError("missing vertical motion or cross-axis movement")
    return {
        "at": row["at"], "orientation": row["orientation"], "viewport": [width, height],
        "origin": row["origin"], "scale": row["scale"], "gtk": row.get("gtk", 3),
        "gtk_version": list(map(int, version)) if version else None, "units": row.get("units", "legacy"),
        "capacities": row["capacity"], "admission": row["admission"], "drags": drags,
        "moves": events["touchmove"], "commands": events["pointer"], "gtk_events": counts["axis"],
        "adjustments": counts["adjust"], "paints": counts["paint"], "markers": events["frame"],
        "rx_bytes": row["rx"], "tx_bytes": row["tx"], "cpu_usec": resources["cpu_usec"],
        "peak_bytes": resources["peak_bytes"],
        "viewer": {k: view[k] for k in ("codec", "drawn", "received", "dropped", "errors", "copies",
                                       "lastAck", "decodeP95Ms", "drawP95Ms")},
    }


def summarize(records):
    counts = Counter(r["orientation"] for r in records)
    if set(counts) != set(SIZES) or len(set(counts.values())) != 1:
        raise ValueError("expected paired portrait and landscape trials")
    if len({(r["gtk"], r["units"], str(r["gtk_version"])) for r in records}) != 1:
        raise ValueError("inconsistent scrolling profile")
    paths = [d for r in records for d in r["drags"]]
    return {
        "sessions": len(records), "gestures": len(paths),
        "max_abs_error_css": max(abs(d["error_css"]) for d in paths),
        "ratio": dist([d["ratio"] for d in paths]),
        "first_image_ms": dist([d["first_ms"] for d in paths]),
        "settled_after_last_move_ms": dist([d["settled_after_move_ms"] for d in paths]),
        "max_gap_ms": max((d["gap_ms"]["max"] for d in paths if d["gap_ms"]), default=None),
        "frames_after_lift": sum(d["after_lift"] for d in paths),
        "rx_bytes": sum(r["rx_bytes"] for r in records),
        "tx_bytes": sum(r["tx_bytes"] for r in records),
        "cpu_usec": sum(r["cpu_usec"] for r in records),
        "peak_bytes": max(r["peak_bytes"] for r in records),
        **{k: sum(r["viewer"][k] for r in records) for k in ("drawn", "dropped", "copies")},
    }


def report(groups):
    common = {}
    trials = []
    failed = []
    sources = {}
    evidence = set()
    by_profile = defaultdict(list)
    geometry = {}
    for name, base, expected, filenames in groups:
        if not re.fullmatch("[A-Za-z0-9_-]{1,48}", name) or name in sources or not filenames:
            raise ValueError("invalid or duplicate group")
        for path in map(Path, filenames):
            raw = path.read_bytes()
            sha = hashlib.sha256(raw).hexdigest()
            if sha in evidence:
                raise ValueError("duplicate raw trial")
            evidence.add(sha)
            row = json.loads(raw)
            if row["bundle_sha256"] != checksum(expected):
                raise ValueError("unexpected guest bundle")
            if datetime.fromisoformat(row["at"]).tzinfo is None:
                raise ValueError("missing timezone")
            env = {k: row[k] for k in ("peer", "chrome", "native", "codec")}
            if not all(env.values()) or (common and common != env):
                raise ValueError("different peer, browser or native binary")
            common = env
            legacy = "gtk" not in row
            if name not in sources:
                validate_sources(Path(base), row["sources"], legacy)
                sources[name] = {"bundle_sha256": expected, "files": row["sources"]}
            if sources[name]["files"] != row["sources"]:
                raise ValueError("mixed code within a group")
            case = {"group": name, "file": path.name, "sha256": sha}
            if row["ok"] is False:
                failed.append({**case, "orientation": row["orientation"], "at": row["at"],
                               "failure": row["failure"][:400], "admission": row.get("admission", []),
                               "exit_code": row.get("exit_code")})
                continue
            if row["ok"] is not True:
                raise ValueError("unknown trial status")
            trial = {**case, **check_run(row)}
            layout = (trial["scale"], trial["origin"])
            if geometry.setdefault(trial["orientation"], layout) != layout:
                raise ValueError("changed display scale or origin")
            trials.append(trial)
            profile = f'{name}_gtk{trial["gtk"]}_{trial["units"]}'
            by_profile[profile].append(trial)

    if not trials:
        raise ValueError("no successful pairs")
    return {
        "schema": 1, "scope": "Chrome CDP to isolated Wayland GTK adjustment and observed marker.",
        "interpretation": "Same finger paths. Scroll distances change. Traffic is per gesture set.",
        "vectors_css": list(VECTORS), "step_css": 4, "hold_ms": 260,
        "environment": common, "sources": sources, "records": trials, "failed_trials": failed,
        "summary": {name: summarize(rows) for name, rows in by_profile.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", nargs="+", action="append", required=True,
                        help="NAME FROZEN_ROOT BUNDLE_SHA256 TRIAL.json [TRIAL.json ...]")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if any(len(g) < 4 for g in args.group):
        parser.error("each --group requires a name, source root, bundle hash and raw trial files")
    if args.out.exists():
        raise FileExistsError(args.out)
    doc = report([(g[0], g[1], g[2], g[3:]) for g in args.group])
    write_json(args.out, doc)
    print(args.out.name, digest(args.out), len(doc["failed_trials"]), "failed")
    for name, group in doc["summary"].items():
        print(name, group["gestures"], group["max_abs_error_css"], group["frames_after_lift"])


if __name__ == "__main__":
    main()
