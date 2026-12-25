"""Measure isolated JS literal scanner high-water and output parity, not child RSS."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time


def measure(root, target, mode):
    sys.path.insert(0, str(root.resolve(strict=True)))
    from chimera_tp.omega_spine.precog_tournament import _extract_js_joined_code_arrays as extract
    from scripts.measure_daemon_working_set import process_memory

    if mode == "file":
        text = target.read_bytes().decode("utf8")
    else:
        interior = "\\\\" * 375000 if mode == "escapes" else "x" * 750000
        text = "const s = \x60" + interior + "\x60;\nconst y=['def f():', '  x=1', '  return x'].join('\\n');"
    baseline = process_memory()
    start = time.perf_counter()
    result = extract(text)
    elapsed = 1000 * (time.perf_counter() - start)
    after = process_memory()
    return dict(mode=mode, file=target.name if mode == "file" else None,
                bytes=len(text.encode()), input_sha256=hashlib.sha256(text.encode()).hexdigest(),
                output_sha256=hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest(),
                blocks=len(result), elapsed_ms=round(elapsed, 3), peak_before=baseline["peak_bytes"],
                peak_after=after["peak_bytes"], peak_delta=after["peak_bytes"] - baseline["peak_bytes"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, required=True)
    cli.add_argument("--target", type=Path)
    cli.add_argument("--mode", default="file", choices=("file", "escapes", "template"))
    args = cli.parse_args()
    if args.mode == "file" and not args.target:
        cli.error("--target must point to a JS file")
    report = measure(args.root, args.target, args.mode)
    print(json.dumps(report))
