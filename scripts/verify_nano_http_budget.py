"""Exercise a disposable local Chimera daemon with an unmodified target repository."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def run(args):
    if not (sys.flags.isolated and sys.flags.no_site):
        raise RuntimeError("Start in a fresh interpreter with -I -B -S")
    root = args.root.resolve(strict=True)
    repo = args.repo.resolve(strict=True)
    base = repo / "local-relay"
    sys.path.insert(0, str(root))
    sys.path.append(str(Path(__file__).resolve().parent))
    from measure_daemon_working_set import process_memory

    started = time.perf_counter()
    stages = []

    def mark(stage, **extra):
        stages.append(dict(stage=stage, ms=round(1000 * (time.perf_counter() - started), 2),
                           **process_memory(), **extra))

    mark("interpreter")
    # The parent owns the temporary directory so Windows disposes all file
    # handles (including thread-local sqlite connections) before cleanup.
    def probe(tmp):
        home = Path(tmp)
        os.environ.update(CHIMERA_AKASHIC_DB=str(home / "sandbox.sqlite"), HOME=tmp, USERPROFILE=tmp,
                          TQUOTA_ADMIN_URL="http://127.0.0.1:1", CHIMERA_CHRONO_PRECOG="0",
                          CHIMERA_NANO_JS_ADAPTER=str(base / "scripts/nano-ast.mjs"))
        import chimera_tp
        from chimera_tp.autopilot import OpsConfig
        from chimera_tp.dashboard import ChimeraDaemon

        if Path(chimera_tp.__file__).resolve().parent != root / "chimera_tp":
            raise ValueError("Unexpected package")
        mark("imports")
        config = OpsConfig(role="server", node_name="isolated-nano", dashboard_bind="127.0.0.1:0",
                           beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0,
                           immortal_v4_port=0, immortal_v6_port=-1, warp_port=-1, edge_proxy_port=-1,
                           nat_punch_port=0, phantom_enabled=False, peer_ipv4="", peer_ipv6="",
                           allowed_query_roots=[tmp, str(repo), str(root)], search_roots=[], edge_targets={})
        daemon = ChimeraDaemon(config=config, ops_dir=home / "ops", auto_seed_on_empty=False).start()
        try:
            port = daemon.http_addr[1]
            mark("started")

            def call(name, folder=repo, **fields):
                params = dict(repo=str(folder), include_psychic_trailer=False, **fields)
                message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "chimera_" + name, "arguments": params}}
                client = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
                try:
                    client.request("POST", "/mcp", json.dumps(message).encode(), {"Content-Type": "application/json"})
                    with client.getresponse() as response:
                        wire = response.read()
                        result = json.loads(wire)["result"]["structuredContent"]
                        if not result.get("ok") or any(not r.get("ok") for r in result.get("results", [])):
                            raise ValueError(f"probe failed {name} {str(result)[:200]}")
                        return len(wire)
                finally:
                    client.close()

            busy = []

            def zoom(pair):
                file, query = pair
                ops = [dict(op="nano_zoom", path="local-relay/src/" + file, query=query)]
                for attempt in range(3):
                    try:
                        return call("xray_batch", ops=ops)
                    except ValueError as exc:
                        if "projection_busy" not in str(exc) or attempt >= 2:
                            raise
                        busy.append(1)
                        time.sleep(0.2 * (attempt + 1))

            def bundle(symbol):
                return call("surgical_bundle", symbol=symbol, hops=2, max_bytes=6500)

            call("bootstrap")
            mark("bootstrap")
            targets = [("server.js", "processResponsesRequest"), ("admin-ui.js", "renderAdminDashboardHtml"),
                       ("optimizer.js", "extractLastPromptText"), ("server.js", "main")]
            symbols = ["processResponsesRequest", "nanoObservations", "extractLastPromptText", "summarizeNanoUsage"]
            inputs = [("zoom", zoom, targets), ("bundle", bundle, symbols)]
            if args.review:
                log = home / "case.log"
                log.write_bytes(b"ok 1 - test result\n" * 10000 + b"FAILED tests/f.py::one\n")
                diff = home / "test.diff"
                diff.write_bytes(b"--- a/mod.py\n+++ b/mod.py\n@@ -1 +1 @@\n-a=1\n+a=2\n")

                def review(subject):
                    op, path = subject
                    return call("xray_batch", home, ops=[dict(op=op, path=path)])
                inputs.append(("review", review, [("nano_test_zoom", log.name), ("nano_diff_zoom", diff.name)]))
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                for iteration in range(args.rounds):
                    for label, read, items in inputs:
                        sizes = list(pool.map(read, items))
                        mark(label, iteration=iteration, count=len(sizes), max_wire=max(sizes))
                    for file in ("server.js", "admin-ui.js"):
                        data = (base / "src" / file).read_text(encoding="utf-8")
                        call("atomic_patch", home, dry_run=True, auto_verify=False,
                             edits=[dict(path=file, content=data)])
                        mark("simulate " + file, iteration=iteration)
        finally:
            daemon.close()
        return len(busy)

    retries = probe(args.scratch)
    mark("closed")
    peak = max(r["peak_bytes"] for r in stages)
    return dict(scope="isolated local HTTP daemon including client, excluding child workers",
                workers=args.workers, rounds=args.rounds, review=args.review, busy_retries=retries,
                peak_bytes=peak, budget_bytes=80 * 2**20, within_budget=peak < 80 * 2**20, stages=stages)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, required=True)
    cli.add_argument("--repo", type=Path, required=True)
    cli.add_argument("--workers", type=int, choices=[1, 2, 3, 4], default=1)
    cli.add_argument("--rounds", type=int, choices=range(1, 11), default=3)
    cli.add_argument("--review", action="store_true")
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--scratch", type=Path, help=argparse.SUPPRESS)
    options = cli.parse_args()
    if options.scratch is None:
        with tempfile.TemporaryDirectory(prefix="nano-http-") as scratch:
            code = subprocess.call([sys.executable, "-I", "-B", "-S", __file__,
                                    *sys.argv[1:], "--scratch", scratch])
        raise SystemExit(code)
    options.scratch = str(options.scratch)
    report = run(options)
    with options.out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    print(json.dumps({k: v for k, v in report.items() if k != "stages"}))
    raise SystemExit(0 if report["within_budget"] else 1)
