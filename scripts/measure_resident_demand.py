"""Measure demand-loaded control and streaming components on a Linux guest.

Each run boots a separate ephemeral daemon in a new empty home. No listeners,
real sessions or production databases are used. The parent owns the guest lease.
"""
from __future__ import annotations

import argparse
import gc
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse


def _sample(start):
    gc.collect()
    keys = {"VmRSS", "VmHWM", "RssAnon", "VmSwap", "Threads"}
    lines = Path("/proc/self/status").read_text().splitlines()
    stats = {key: int(value.split()[0]) for line in lines
             for key, _, value in [line.partition(":")] if key in keys}
    return dict(ms=round((time.perf_counter() - start) * 1000, 3),
                rss_kib=stats["VmRSS"], peak_kib=stats["VmHWM"], anon_kib=stats["RssAnon"],
                swap_kib=stats["VmSwap"], threads=stats["Threads"], modules=len(sys.modules),
                history=(Path.home() / "ops/timemachine").exists(),
                loaded=[m for m in ("ct_scanner", "precog_conduit")
                        if "chimera_tp.platform." + m in sys.modules])


def _trial(release):
    start = time.perf_counter()
    sys.path.insert(0, str(release))
    from chimera_tp import dashboard as d

    if Path(d.__file__).resolve().parents[1] != release:
        raise RuntimeError("unexpected import path")
    config = d.OpsConfig(beam_port=0, query_port=0, dashboard_bind="127.0.0.1:0")
    app = d.ChimeraDaemon(config=config, ops_dir=Path.home() / "ops")
    try:
        boot = _sample(start)
        for _ in range(3):
            app.get_cached_status()
            app.platform.capabilities()
            app.platform.pulse_summary()
        control = _sample(start)
        # Exercise the normal coding-agent path without starting any build.
        bus = app.platform.agent_bus
        if bus.symbiont.noosphere is None or app.omega_spine is None:
            raise RuntimeError("missing agent engine")
        agent = _sample(start)
        for route in ("/v1/dna/list", "/v1/openai/precog/stats", "/v1/openai/turns"):
            status, body = app.platform.handle_get(urlparse(route), {}, client_ip="127.0.0.1")
            if status != 200 or body.get("ok") is not True:
                raise RuntimeError("feature unavailable")
        streaming = _sample(start)
        return dict(epoch=release.name, boot=boot, control=control, agent=agent, streaming=streaming)
    finally:
        app.close()


def benchmark(before, after, pairs, recheck):
    rows = []
    for pair in range(pairs):
        for root in (before, after)[::(-1 if pair % 2 else 1)]:
            recheck()
            with tempfile.TemporaryDirectory() as scratch:
                profile = dict(os.environ, HOME=scratch, TMPDIR=scratch, PYTHONNOUSERSITE="1")
                profile.pop("PYTHONPATH", None)
                command = [sys.executable, "-B", "-s", str(Path(__file__).resolve()), "--probe",
                           str(root.resolve())]
                output = subprocess.check_output(command, timeout=45, env=profile, cwd=scratch)
                rows.append(dict(pair=pair, **json.loads(output)))
    recheck()
    report = dict(pairs=pairs, rows=rows)
    report["summary"] = check(report, before.name, after.name)
    return report


def check(report, before, after):
    pairs = report["pairs"]
    rows = report["rows"]
    if pairs < 4 or len(rows) != pairs * 2 or before == after:
        raise ValueError("incomplete memory pairs")
    stages = ("boot", "control", "agent", "streaming")
    for i, row in enumerate(rows):
        pair, order = divmod(i, 2)
        candidate = bool((pair + order) % 2)
        if row["pair"] != pair or row["epoch"] != (after if candidate else before):
            raise ValueError("unexpected release or trial order")
        elapsed, peak = 0, 0
        for stage in stages:
            stats = row[stage]
            loaded = not candidate or stage == "streaming"
            if (stats["history"] is not loaded or stats["loaded"] != (
                    ["ct_scanner", "precog_conduit"] if loaded else [])):
                raise ValueError("incorrect feature lifetime")
            if (not 0 < stats["anon_kib"] <= stats["rss_kib"] <= stats["peak_kib"] < 80 * 1024
                    or stats["swap_kib"] != 0 or not elapsed < stats["ms"] < 45000
                    or stats["peak_kib"] < peak or stats["threads"] < 1 or stats["modules"] < 1):
                raise ValueError("invalid memory sample")
            elapsed, peak = stats["ms"], stats["peak_kib"]
    keys = ("ms", "rss_kib", "anon_kib", "peak_kib", "modules", "threads")
    summary = {
        arm: {stage: {key: statistics.median(r[stage][key] for r in rows if r["epoch"] == epoch)
                      for key in keys} for stage in stages}
        for arm, epoch in (("baseline", before), ("candidate", after))
    }
    if "summary" in report and report["summary"] != summary:
        raise ValueError("inconsistent resident summary")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("requires /proc on Linux")
    print(json.dumps(_trial(args.probe.resolve()), allow_nan=False))
