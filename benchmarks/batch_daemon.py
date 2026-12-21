"""Offline mixed HTTP/MCP verification against a temporary local daemon.

Requires psutil for RSS observation. The optional Playwright exercise uses
a managed, headless test profile and answers all page requests in memory.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def browser_probe(anchor: str, grid) -> dict:
    from playwright.sync_api import sync_playwright

    from chimera_tp.platform.client import ChimeraClient

    a = ChimeraClient("fixture-alpha", anchor_url=anchor, auto_register=False)
    b = ChimeraClient("fixture-beta", anchor_url=anchor, auto_register=False)
    assert a.available and b.available

    def check(context, name):
        page = context.new_page()
        page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<title>Test</title>"))
        page.goto("http://127.0.0.1:32123/")
        assert not context.cookies() and page.evaluate("localStorage.getItem('repo')") is None
        page.evaluate("s => {localStorage.setItem('repo', s); document.cookie = 'project='+s}", name)
        return page

    simultaneous = False
    with sync_playwright() as playwright:
        with a.browser_context(playwright) as ca:
            pa = check(ca, "alpha")
            from chimera_tp.platform.batch_scheduler import shared_scheduler
            if shared_scheduler().stats()["limits"]["browser"] == 2:
                with b.browser_context(playwright) as cb:
                    pb = check(cb, "beta")
                    assert pb.evaluate("document.cookie") == "project=beta"
                    simultaneous = True
            assert pa.evaluate("localStorage.repo") == "alpha"
            assert pa.evaluate("document.cookie") == "project=alpha"
        with b.browser_context(playwright) as cb:
            check(cb, "gamma")
    state = grid.status()
    assert state["launches"] == 1 and state["active_sessions"] == 0
    return {"check": "passed", "launches": state["launches"], "remaining": 0,
            "simultaneous": simultaneous}


def clients_probe(daemon, roots, rounds):
    from chimera_tp.platform.client import ChimeraClient

    runtime = daemon.platform
    sessions = [ChimeraClient(f"dispatch-{i}", anchor_url=runtime.anchor_url, auto_register=False)
                for i in range(len(roots))]
    assert all(c.available for c in sessions)
    code = "import os;print(int(os.environ['OUT_parent'])+1)"
    barrier = threading.Barrier(len(roots))
    counts = {"http": 0, "mcp": 0}

    def one(i, iteration):
        jobs = [{"id": "parent", "argv": [sys.executable, "-I", "-S", "-B", "-c", f"print({i})"]},
                {"id": "unrelated", "argv": [sys.executable, "-I", "-S", "-B", "-c", "print('test')"]},
                {"id": "child", "after": "parent", "argv": [sys.executable, "-I", "-S", "-B", "-c", code]}]
        root = str(roots[i])
        barrier.wait(timeout=15)
        if (i + iteration) % 2:
            out = sessions[i].agent_exec_batch(jobs, cwd=root, max_concurrency=1, use_cache=False)
            assert not out.get("via"), out.get("via")
            kind = "http"
        else:
            out = daemon.omega_spine.mcp.call_tool("chimera_commit_verify", {
                "repo": root, "jobs": jobs, "use_cache": False,
            })
            kind = "mcp"
        assert out.get("ok") and out["batch_mode"] == "lab", str(out)[:180]
        assert [row["preview"].strip() for row in out["results"]] == [str(i), "test", str(i + 1)]
        assert all("queue_ms" in row for row in out["results"])
        return kind

    with ThreadPoolExecutor(len(roots)) as pool:
        for iteration in range(rounds):
            futures = [pool.submit(one, i, iteration) for i in range(len(roots))]
            for future in futures:
                counts[future.result(timeout=90)] += 1
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=8)
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if not 1 <= args.rounds <= 100:
        parser.error("rounds must be within 1..100")
    if args.out and args.out.exists():
        parser.error("reuse of output files is disabled")
    os.environ["CHIMERA_BATCH_MODE"] = "lab"
    import psutil

    from chimera_tp.autopilot import OpsConfig
    from chimera_tp.dashboard import ChimeraDaemon
    from chimera_tp.platform.batch_scheduler import shared_scheduler

    this = psutil.Process()
    def rss():
        return round(this.memory_info().rss / (1024 ** 2), 3)

    with tempfile.TemporaryDirectory(prefix="chimera-dispatch-") as temporary:
        root = Path(temporary)
        roots = [root / f"project{i}" for i in range(5)]
        for path in roots:
            path.mkdir()
        cfg = OpsConfig(
            node_name="dispatch-unit", role="controller", dashboard_bind="127.0.0.1:0",
            beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0, warp_port=-1,
            edge_proxy_port=-1, allowed_query_roots=[temporary], search_roots=[temporary],
            edge_targets={}, phantom_enabled=False,
        )
        daemon = ChimeraDaemon(config=cfg, ops_dir=root / "ops", auto_seed_on_empty=False).start()
        try:
            assert daemon.platform.anchor_url.startswith("http://127.0.0.1:")
            assert not daemon.platform.anchor_url.endswith(":9780")
            initial = rss()
            samples = []
            stop = threading.Event()
            def observe():
                while not stop.wait(0.025):
                    samples.append(rss())

            thread = threading.Thread(target=observe, daemon=True)
            thread.start()
            started = time.monotonic()
            browser = None
            try:
                calls = clients_probe(daemon, roots, args.rounds)
                batch_seconds = round(time.monotonic() - started, 3)
                if args.browser:
                    browser = browser_probe(daemon.platform.anchor_url, daemon.platform.browser)
            finally:
                stop.set()
                thread.join(timeout=2)
            stats = shared_scheduler().stats()
            assert not stats["active"] and not stats["waiting"]
            assert stats["submitted"] == stats["finished"] == args.rounds * 5 * 3
            assert stats["peak"] <= stats["capacity"]
            assert not any(stats["aux"].values())
            summary = {
                "calls": calls, "seconds": batch_seconds,
                "observed_seconds": round(time.monotonic() - started, 3),
                "samples": len(samples), "initial_mib": initial,
                "sampled_peak_mib": max([initial, *samples, rss()]), "end_mib": rss(),
                "scheduler": stats,
            }
            # Windows also reports an OS high-water mark across the entire
            # process lifetime, including startup and short-lived allocations.
            peak = getattr(this.memory_info(), "peak_wset", None)
            if peak is not None:
                summary["process_peak_mib"] = round(peak / (1024 ** 2), 3)
            if browser is not None:
                summary["browser"] = browser
            print(json.dumps(summary), flush=True)
            if args.out:
                with args.out.open("x", encoding="utf-8") as stream:
                    json.dump(summary, stream, indent=2)
                    stream.write("\n")
            if max(summary["sampled_peak_mib"], summary.get("process_peak_mib", 0)) >= 80:
                raise SystemExit(3)
        finally:
            daemon.platform.agent_bus.close()
            daemon.close()


if __name__ == "__main__":
    main()
