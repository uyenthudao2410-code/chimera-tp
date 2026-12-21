"""Exercise JSON-RPC over real loopback HTTP, using only a private test daemon.

The temporary daemon uses a random port and only reads the selected inputs.
No command depends on a user-supplied service address.
"""
from __future__ import annotations

import argparse
import http.client
import itertools
import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit

from .source_audit import audit
from .source_trials import CID, MODES, Project, compare, require


class Loopback:
    def __init__(self, anchor):
        parsed = urlsplit(anchor)
        require(parsed.hostname == "127.0.0.1" and parsed.port not in (None, 9780), "wrong daemon")
        self.port = parsed.port
        self.serial = itertools.count(1)
        self.local = threading.local()
        self.all = []
        self.calls = 0
        self.guard = threading.Lock()

    def send(self, method, params):
        conn = self.local.conn
        request_id = next(self.serial)
        request = dict(jsonrpc="2.0", id=request_id, method=method, params=params)
        data = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode()
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if getattr(self.local, "sid", None):
            headers["Mcp-Session-Id"] = self.local.sid
        conn.request("POST", "/mcp", data, headers)
        response = conn.getresponse()
        raw = response.read()
        require(response.status == 200, f"HTTP status {response.status}")
        if method == "initialize":
            self.local.sid = response.getheader("Mcp-Session-Id")
            require(self.local.sid, "no session")
        result = json.loads(raw)
        require(result.get("id") == request_id and "result" in result, "invalid RPC reply")
        return result["result"]

    def __call__(self, name, arguments):
        if not hasattr(self.local, "conn"):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=55)
            self.local.conn = conn
            with self.guard:
                self.all.append(conn)
            self.send("initialize", {
                "protocolVersion": "2025-03-26",
                "clientInfo": {"name": "source-trial", "version": "1"},
                "capabilities": {},
            })
        result = self.send("tools/call", dict(name=name, arguments=arguments))
        with self.guard:
            self.calls += 1
        return result["structuredContent"]

    def close(self):
        for conn in self.all:
            conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="+", type=Path)
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--bundle", action="store_true", help="query all v4 projects in one HTTP POST")
    parser.add_argument("--pairs", type=int, default=30)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.bundle and args.mode == "git":
        parser.error("Git probes need independent live jobs")
    roots = [p.resolve(strict=True) for p in args.roots]
    if args.out and args.out.exists():
        parser.error("use a new filename")
    if len(set(roots)) != len(roots) or len(roots) not in (4, 5) or not 5 <= args.pairs <= 100:
        parser.error("supply four or five different roots and 5..100 pairs")
    os.environ["CHIMERA_BATCH_MODE"] = "lab"
    import psutil

    from chimera_tp.autopilot import OpsConfig
    from chimera_tp.dashboard import ChimeraDaemon
    from chimera_tp.platform.syntax_worker import shutdown

    proc = psutil.Process()
    with tempfile.TemporaryDirectory(prefix="source-loopback-") as temp:
        stage = Path(temp)
        scratch = args.mode in ("edit", "verified_edit")
        projects = [Project(p, stage / str(i) if scratch else None, args.mode) for i, p in enumerate(roots)]
        allowed = [str(item.root) for item in projects]
        # A loopback benchmark crossing the scheduler's 15-second tick must
        # not start the daily telemetry run or retain its Windows file lease.
        cfg = OpsConfig(
            node_name="source-trial", role="controller", dashboard_bind="127.0.0.1:0",
            daily_time="24:00",
            beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0, warp_port=-1,
            edge_proxy_port=-1, allowed_query_roots=allowed, search_roots=[temp],
            edge_targets={}, phantom_enabled=False,
        )
        daemon = ChimeraDaemon(config=cfg, ops_dir=stage / "ops", auto_seed_on_empty=False).start()
        try:
            endpoint = Loopback(daemon.platform.anchor_url)
            views = None
            try:
                if args.bundle:
                    from chimera_tp.platform.source_views import SourceViews
                    views = SourceViews(daemon.platform.anchor_url, conversation_id=CID)
                report = compare(projects, args.pairs, args.mode, endpoint, views)
                report["platform"] = sys.platform
                report["transport"] = "loopback_http_jsonrpc"
                report["tool_calls"] = endpoint.calls
                report["sessions"] = len(endpoint.all)
                if views is not None:
                    report.update(transport="loopback_http_batch", v3_posts=endpoint.calls,
                                  v4_posts=views.posts, sessions=len(endpoint.all) + 1,
                                  tool_calls=endpoint.calls + views.posts * len(roots))
                stats = proc.memory_info()
                report["rss_end_mib"] = round(stats.rss / 2**20, 3)
                if hasattr(stats, "peak_wset"):
                    report["process_peak_mib"] = round(stats.peak_wset / 2**20, 3)
                require(report["tool_calls"] == len(roots) * (args.pairs + 1) * (3 if args.mode == "git" else 2),
                        "call count")
                report["summary"] = audit(report)
                print(json.dumps({k: v for k, v in report.items() if k in (
                    "summary", "sessions", "tool_calls", "process_peak_mib", "rss_end_mib")}))
                if report.get("process_peak_mib", report["rss_end_mib"]) >= 80:
                    raise SystemExit(3)
            finally:
                if views is not None:
                    views.close()
                endpoint.close()
        finally:
            shutdown()
            daemon.platform.agent_bus.close()
            daemon.close()

    if args.out:
        with args.out.open("x", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
            f.write("\n")


if __name__ == "__main__":
    main()
