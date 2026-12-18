"""Verify mobile trial journals and export a self-contained local report.

Run against the matching source tree with --check-source to verify all
producer fingerprints. Rebuilding an earlier report without that option
still verifies the journal hashes, trial plan and timings independently.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from urllib.parse import parse_qs

from . import display_swipe
from .bench_display_touch import LIMITS, SIZES, summary, touch_source, verify_trial
from .display_pointer import compare_pointer
from .run_display_matrix import digest, write_json


SCORERS = {
    "chimera.mobile-wayland.v1": summary,
    "chimera.mobile-pointer.v1": compare_pointer,
    "chimera.mobile-swipe.v1": display_swipe.summarize,
    display_swipe.WHEEL_SCHEMA: display_swipe.compare_wheel,
}
SHA = re.compile("[a-f0-9]{64}")


def require(check, problem):
    if not check:
        raise ValueError(problem)


def expected_plan(count, rdp, *, contacts=None):
    require(count in (4, 8, 16), "unsupported number of mobile trials")
    result = []
    for turn in range(count // 4):
        for index, name in enumerate(SIZES):
            arms = ["rdp" if rdp else "avc", "tiles420"]
            if (index + turn) % 2:
                arms.reverse()
            result.extend({"turn": turn + 1, "orientation": name, "arm": arm} for arm in arms)
    if contacts is not None:
        display_swipe.swipe_steps(contacts)
        for entry in result:
            entry["web_contacts"] = contacts
    return result


def validate(row, case, manifest):
    schema = manifest["schema"]
    rdp = schema in ("chimera.mobile-pointer.v1", display_swipe.WHEEL_SCHEMA)
    swipe = schema in ("chimera.mobile-swipe.v1", display_swipe.WHEEL_SCHEMA)
    verify_trial(row, case, rdp=rdp, swipe=swipe)
    require(row["exit_code"] == 0 and row["errors"] == [], "observer or guest error")
    resources = row["guest"]["resources"]
    require(resources["guest_start"] == "quiet" and "trace" not in resources, "traced or cold session")
    require(0 < resources["peak_tasks"] <= LIMITS["tasks"] and resources["cpu_usec"] > 0
            and 0 < resources["peak_bytes"] <= LIMITS["memory_mib"] * 1048576, "invalid resource accounting")
    require(0 < row["scroll_down_bytes"] <= row["rx"] and row["tx"] > 0, "invalid traffic accounting")
    if not swipe:
        require(0 < row["tap_down_bytes"] <= row["rx"] - row["scroll_down_bytes"], "invalid click bytes")
    if case["arm"] != "rdp":
        require(row["chrome"] == manifest["chrome"], "different Chrome builds")
        urls = [e[2] for e in row["events"] if e[1] == "start"]
        require(len(urls) == 1, "unexpected reconnect")
        query = parse_qs(urls[0].lstrip("?"))
        require(query.get("codec") == ["h264"] and "chroma444" not in query, "wrong display profile")
        require(all(query.get(k) == ["1"] for k in ("switch", "copyrect", "columns", "adaptive")),
                "lost mobile video capability")
        if "web_scroll" in manifest:
            require(manifest["web_scroll"] == {"version": 1, "mode": "text", "unit": "1/16 remote pixel"},
                    "invalid touch units")
            require(query.get("axis") == ["1"] and display_swipe.scroll_format(row["events"]) == 5,
                    "lost negotiated pixel scrolling")
        else:
            require("axis" not in query, "legacy report contained unlabelled pixel scrolling")
        require(query.get("tiles420") == (["1"] if case["arm"] == "tiles420" else None),
                "unexpected exact-tiles negotiation")
    for name in ("initial_quality", "final_quality"):
        quality = row[name]
        source, image = quality["source_sha256"], quality["received_sha256"]
        require(SHA.fullmatch(source) and SHA.fullmatch(image), "invalid RGB fingerprint")
        require(quality["exact_rgb"] == (source == image) == (quality["mean_absolute_error"] == 0),
                "inconsistent RGB evidence")
    return row


def report(directory, *, check_source=False, bundle=None, mstscax=None):
    root = Path(directory)
    manifest = json.loads((root / "manifest.json").read_bytes())
    final = json.loads((root / "complete.json").read_bytes())
    require(all(final.get(k) == v for k, v in manifest.items()), "manifest changed after measurement")
    schema = manifest["schema"]
    require(schema in SCORERS and manifest["limits"] == LIMITS, "unknown protocol or resource controls")
    rdp = schema in ("chimera.mobile-pointer.v1", display_swipe.WHEEL_SCHEMA)
    require(SHA.fullmatch(manifest["bundle_sha256"]), "invalid guest fingerprint")
    if bundle is not None:
        require(manifest["bundle_sha256"] == bundle, "guest bundle changed")
    if check_source:
        require(manifest["sources"] == touch_source(), "producer files changed")
    if rdp:
        require(manifest["rdp_renderer"] == "software" and SHA.fullmatch(manifest["mstscax_sha256"]),
                "invalid RDP client identity")
        if mstscax is not None:
            require(digest(mstscax) == manifest["mstscax_sha256"], "different RDP control")
    if schema == display_swipe.WHEEL_SCHEMA:
        require((manifest["rdp_wheel_commands"], manifest["rdp_wheel_gap_ms"])
                == (display_swipe.WHEEL_COMMANDS, display_swipe.WHEEL_GAP_MS),
                "changed wheel train")
    contacts = manifest.get("web_contacts")
    if schema in ("chimera.mobile-swipe.v1", display_swipe.WHEEL_SCHEMA):
        # Historical journals had only the two-contact trace. A newer
        # journal must name the same count in the manifest and every trial.
        steps = display_swipe.swipe_steps(manifest.get("web_contacts", 2))
        require((manifest["steps"], manifest["target_hz"], manifest["span_css_px"], manifest["hold_ms"])
                == (steps, display_swipe.HZ, display_swipe.SPAN, display_swipe.HOLD_MS),
                "changed gesture")
    else:
        require("web_contacts" not in manifest, "unexpected swipe metadata")
    plan = expected_plan(len(manifest["plan"]), rdp, contacts=contacts)
    require(manifest["plan"] == plan, "incomplete or reordered plan")
    files = sorted(root.glob("[0-9]*.json"))
    require({f.name: digest(f) for f in files} == final["raw_sha256"], "missing, extra or altered records")
    rows, failed = [], []
    by_trial = {}
    for path in files:
        row = json.loads(path.read_bytes())
        require(row["case"] == path.stem, "wrong trial id")
        index = int(path.name.split("-")[0])
        require(1 <= index <= len(plan), "trial outside plan")
        case = plan[index - 1]
        require(all(row[k] == v for k, v in case.items()), "trial label mismatch")
        require(row.get("web_contacts") == contacts and
                ("web_contacts" not in row or type(row["web_contacts"]) is int), "contact count mismatch")
        attempt = int(path.stem.rsplit("-", 1)[1])
        require(attempt >= 1 and path.stem == f"{index:03d}-{case['orientation']}-{case['arm']}-{attempt}",
                "unexpected filename")
        by_trial.setdefault(index, []).append((attempt, row))
    for index, case in enumerate(plan, 1):
        attempts = sorted(by_trial.get(index, []))
        require([i for i, _ in attempts] == list(range(1, len(attempts) + 1)), "missing attempt")
        require(attempts and [r["ok"] for _, r in attempts] == [False] * (len(attempts)-1) + [True],
                "incomplete trial or repeated successful attempt")
        for _, r in attempts[:-1]:
            failed.append({k: r.get(k) for k in ("case", "admission", "at", "failure")})
        rows.append(validate(attempts[-1][1], case, final))
    require(final["cases"] == [row["case"] for row in rows] and final["failed"] == len(failed),
            "unexpected selection of samples")
    score = SCORERS[schema]
    require(final["summary"] == score(rows), "invalid aggregate scores")
    return {
        **final, "failed_trials": failed, "records": rows,
        **{name: score([r for r in rows if r["orientation"] == name]) for name in SIZES},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--check-source", action="store_true")
    parser.add_argument("--bundle")
    parser.add_argument("--mstscax", type=Path)
    args = parser.parse_args()
    data = report(args.directory, check_source=args.check_source, bundle=args.bundle, mstscax=args.mstscax)
    write_json(args.out, data)
    print(args.out.name, digest(args.out), len(data["records"]), "valid", data["failed"], "failed")


if __name__ == "__main__":
    main()
