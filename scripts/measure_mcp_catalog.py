"""Measure first discovery, subsequent session creation and the cost of doing both.

Each observation runs in an isolated process and empty home. Times cover the
dashboard's MCP dispatch and JSON serialization, excluding HTTP and TCP. A
session and a ping must work after a stateless probe in the same process.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

SCHEMA_SHA256 = "d3ade6ed0d87f39b2c59b7ddfb134ea2ef8f8fa6ecbbcbcf7d152581ac258019"
NAMES = ("discovery", "initialize", "attached", "ping")


def _memory():
    gc.collect()
    if sys.platform == "win32":
        import psutil

        info = psutil.Process().memory_info()
        return dict(rss=info.rss, private=info.private, peak=info.peak_wset, swap=None)
    fields = {}
    for line in Path("/proc/self/status").read_text().splitlines():
        name, _, value = line.partition(":")
        if name in {"VmRSS", "RssAnon", "VmHWM", "VmSwap"}:
            fields[name] = int(value.split()[0]) * 1024
    return dict(rss=fields["VmRSS"], private=fields["RssAnon"], peak=fields["VmHWM"],
                swap=fields["VmSwap"])


def _schema(reply):
    tools = reply["result"]["tools"]
    wire = json.dumps(tools, sort_keys=True, separators=(",", ":")).encode()
    return dict(sha256=hashlib.sha256(wire).hexdigest(), tools=len(tools),
                schema_bytes=len(json.dumps(tools).encode()))


def _trial(release: Path):
    sys.path.insert(0, str(release))
    from chimera_tp import dashboard

    if Path(dashboard.__file__).resolve().parents[1] != release:
        raise RuntimeError("unexpected release")
    config = dashboard.OpsConfig(beam_port=0, query_port=0, dashboard_bind="127.0.0.1:0")
    app = dashboard.ChimeraDaemon(config=config, ops_dir=Path.home() / "ops", auto_seed_on_empty=False)
    try:
        app.get_cached_status()
        app.platform.capabilities()
        app.platform.pulse_summary()
        if app.platform.agent_bus.symbiont.noosphere is None or app._omega_spine is not None:
            raise RuntimeError("unexpected cold state")
        before = _memory()
        answers = []
        session = ""
        dispatch = getattr(app, "_mcp_post", None)
        for index, method in enumerate(("tools/list", "initialize", "tools/list", "ping")):
            request = json.dumps(dict(jsonrpc="2.0", id=index, method=method, params={})).encode()
            headers = {"Mcp-Session-Id": session} if session else {}
            start = time.perf_counter_ns()
            handler = dispatch or app.omega_spine.mcp.handle_post
            code, response, extra = handler(request, headers)
            wire = json.dumps(response, ensure_ascii=False).encode()
            ns = time.perf_counter_ns() - start
            parsed = json.loads(wire)
            if code != 200 or parsed["id"] != index or "error" in parsed:
                raise ValueError("unexpected MCP response")
            if index == 1:
                session = extra["Mcp-Session-Id"]
                if not session.startswith("mcp_") or not parsed["result"]["protocolVersion"]:
                    raise ValueError("session initialization")
            if extra.get("Mcp-Session-Id", "") != session:
                raise ValueError("unexpected session header")
            if method == "ping" and parsed["result"] != {}:
                raise ValueError("ping response")
            answers.append(dict(
                name=NAMES[index], id=parsed["id"], ns=ns, code=code, session=bool(session),
                schema=_schema(parsed) if method == "tools/list" else None,
                runtime=app._omega_spine is not None,
                imported="chimera_tp.omega_spine.streamable_mcp" in sys.modules, memory=_memory(),
            ))
        status = app.omega_spine.mcp.status()
        return dict(epoch=release.name, pid=os.getpid(), before=before, messages=answers,
                    platform=sys.platform, requests=status["stats"]["requests"],
                    tool_calls=status["stats"]["tool_calls"], sessions=status["active_mcp_sessions"])
    finally:
        app.close()


def check(data, prior, epoch, *, linux):
    runs = data["runs"]
    if data["pairs"] != 6 or len(runs) != 12 or prior == epoch:
        raise ValueError("catalog pairs")
    for index, run in enumerate(runs):
        pair, turn = divmod(index, 2)
        candidate = bool((pair + turn) % 2)
        if (run["pair"] != pair or run["epoch"] != (epoch if candidate else prior)
                or run["platform"] != ("linux" if linux else "win32") or type(run["pid"]) is not int
                or run["pid"] <= 0 or run["requests"] != 4 or run["tool_calls"] != 0 or run["sessions"] != 1):
            raise ValueError("catalog run")
        if len(run["messages"]) != len(NAMES):
            raise ValueError("catalog coverage")
        for i, row in enumerate(run["messages"]):
            expected = i != 0 or not candidate
            if (row["name"] != NAMES[i] or row["id"] != i or row["code"] != 200
                    or type(row["ns"]) is not int or not 0 < row["ns"] < 15_000_000_000
                    or row["session"] is not (i > 0) or row["runtime"] is not expected
                    or row["imported"] is not expected):
                raise ValueError("catalog lifetime")
            schema = dict(sha256=SCHEMA_SHA256, tools=6, schema_bytes=10744)
            if row["schema"] != (schema if i in (0, 2) else None):
                raise ValueError("catalog schema")
        peak = 0
        for point in [run["before"], *(r["memory"] for r in run["messages"])]:
            if (not 0 < point["rss"] <= point["peak"] < 80 << 20 or point["peak"] < peak
                    or not 0 < point["private"] < math.inf or point["swap"] != (0 if linux else None)):
                raise ValueError("catalog memory")
            peak = point["peak"]

    summary = {}
    for arm, release in (("baseline", prior), ("candidate", epoch)):
        group = [r for r in runs if r["epoch"] == release]
        stats = {}
        for i, name in enumerate(NAMES):
            stats[name + "_us"] = statistics.median(r["messages"][i]["ns"] for r in group) / 1000
        stats["combined_us"] = statistics.median(
            sum(m["ns"] for m in r["messages"]) for r in group
        ) / 1000
        for label, index in (("discovery", 0), ("after", -1)):
            for metric in ("rss", "private"):
                stats[label + "_" + metric + "_growth"] = statistics.median(
                    r["messages"][index]["memory"][metric] - r["before"][metric] for r in group
                )
        summary[arm] = stats
    if "summary" in data and data["summary"] != summary:
        raise ValueError("catalog summary")
    return summary


def benchmark(prior, candidate, recheck=lambda: None):
    runs = []
    for pair in range(6):
        for release in (prior, candidate)[::(-1 if pair % 2 else 1)]:
            recheck()
            with tempfile.TemporaryDirectory(prefix="chimera-catalog-") as directory:
                env = dict(os.environ, HOME=directory, USERPROFILE=directory, TMPDIR=directory,
                           PYTHONHASHSEED="37", PYTHONNOUSERSITE="1")
                env.pop("PYTHONPATH", None)
                if sys.platform == "linux":
                    env["PYTHONMALLOC"] = "pymalloc"
                command = [sys.executable, "-B", "-s", str(Path(__file__).resolve()),
                           "--probe", str(release.resolve())]
                result = subprocess.check_output(command, cwd=directory, timeout=45, env=env)
                runs.append(dict(pair=pair, **json.loads(result)))
    recheck()
    data = dict(runs=runs, pairs=6)
    data["summary"] = check(data, prior.name, candidate.name, linux=sys.platform == "linux")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.probe:
        print(json.dumps(_trial(args.probe.resolve()), allow_nan=False))
        return
    if not args.baseline or not args.candidate or not args.out or args.out.exists():
        parser.error("supply both release directories and an unused report path")
    data = benchmark(args.baseline, args.candidate)
    with args.out.open("x", encoding="utf8") as stream:
        json.dump(data, stream, allow_nan=False)
    print(json.dumps(data["summary"]))


if __name__ == "__main__":
    main()
