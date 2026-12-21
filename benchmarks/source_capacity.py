"""Exercise the real loopback daemon at snapshot row and manifest limits."""
from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

from .source_audit import check


def make_project(root):
    """Exactly 256 files totalling 8 MiB, with 32 UTF-8 Python sources."""
    root.mkdir()
    names = []
    for i in range(256):
        suffix = "py" if i < 32 else "js"
        name = f"item-{i:03}.{suffix}"
        start = b"def item(): pass\n#" if i < 32 else b"function item() {}\n//"
        content = start + f" block_{i} ".encode()
        (root / name).write_bytes(content.ljust(32768, b"x"))
        names.append(name)
    return names


def measure(daemon, roots, names):
    import psutil

    from chimera_tp.platform.source_views import SourceViews
    from chimera_tp.platform.syntax_worker import shutdown

    process = psutil.Process()
    samples = []
    parser_peaks = []

    def sample():
        samples.append(round(process.memory_info().rss / 2**20, 3))
        for child in process.children():
            try:
                if any(v.endswith("syntax_worker.py") for v in child.cmdline()):
                    info = child.memory_info()
                    parser_peaks.append(round(getattr(info, "peak_wset", info.rss) / 2**20, 3))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

    sample()
    anchor = daemon.platform.anchor_url
    check(anchor.startswith("http://127.0.0.1:") and not anchor.endswith(":9780"), "wrong endpoint")
    with ExitStack() as stack:
        clients = [stack.enter_context(SourceViews(anchor)) for _ in roots]
        specs = [dict(repo=root, paths=names, literals=["item", "block_", "def ", "function "]) for root in roots]

        def ask(i, spec):
            row, = clients[i].query([spec])
            return row

        def read(i):
            row = ask(i, specs[i])
            check(row["ok"], row.get("error", "unknown"))
            summary = row["summary"]
            check(summary["files"] == 256 and summary["bytes"] == 8 * 1024**2, "manifest")
            check(summary["symbols"] == 256 and summary["lf"] == 256 and
                  summary["literal_counts"] == {"item": 256, "block_": 256, "def ": 32, "function ": 224},
                  "facts")
            return row

        def pinned(i):
            return dict(repo=roots[i], action="pinned", snapshot_id=initial[i]["snapshot_id"])

        start = time.perf_counter()
        initial = [read(0)]
        sample()
        with ThreadPoolExecutor(5) as pool:
            initial.extend(pool.map(read, range(1, 6)))
            sample()
            store = daemon.omega_spine.mcp._source_facts
            before = store.stats()
            check(before["frames"] == 6 and before["file_rows"] == 1536, "row budget")
            read(6)
            sample()
            check(ask(0, pinned(0)).get("error") == "snapshot_unavailable", "LRU eviction")
            check(ask(6, pinned(1)).get("error") == "snapshot_unavailable", "scope mismatch")

            def followups(i):
                for j in range(100):
                    row = ask(i, dict(pinned(i), select=names[j:j + 10]))
                    check(row["ok"] and row["summary"]["symbols"] == 10 and row["disk_checked"] == 0,
                          "selection or snapshot")
                return 100

            hits = sum(pool.map(followups, range(1, 6)))
            sample()
            sentinel = roots[1] / names[10]
            old = sentinel.stat()
            sentinel.write_bytes(sentinel.read_bytes().replace(b"block_", b"BLOCK_"))
            os.utime(sentinel, ns=(old.st_atime_ns, old.st_mtime_ns))
            check(sentinel.stat().st_size == old.st_size and sentinel.stat().st_mtime_ns == old.st_mtime_ns,
                  "same timestamp and length fixture")
            updated = ask(1, dict(pinned(1), action="refresh"))
            check(updated["ok"] and updated["disk_checked"] == 256 and updated["analyzed"] == 1,
                  "missed same-size edit")
            check(updated["summary"]["literal_counts"]["block_"] == 255, "updated literal")
            sample()
            after = store.stats()
            check(after["file_rows"] == 1536 and after["frames"] == 6, "cache growth")
            rejects = [
                ask(1, dict(specs[1], paths=names + ["overflow.js"])),
                ask(1, dict(specs[1], paths=["../escape.py"])),
            ]
            check([r["error"] for r in rejects] == ["invalid_path_count", "invalid_path"], "invalid inputs")
            check(store.stats() == after, "invalid inputs changed cache size")
        shutdown()
        sample()
        stats = process.memory_info()
        peak = round(getattr(stats, "peak_wset", max(samples) * 2**20) / 2**20, 3)
        check(peak < 80, f"peak {peak} MiB")
        return dict(loaded=7, files_per_project=256, bytes_per_project=8 * 1024**2,
                    simultaneous_projects=5, historical_queries=hits,
                    frames=after["frames"], file_rows=after["file_rows"], evicted=True,
                    rejected=4, checked_on_refresh=updated["disk_checked"],
                    analyzed_on_refresh=updated["analyzed"], tool_posts=sum(c.posts for c in clients),
                    daemon_rss_samples_mib=samples, process_peak_mib=peak,
                    parser_sampled_peak_mib=max(parser_peaks, default=None),
                    elapsed_s=round(time.perf_counter() - start, 3))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out and args.out.exists():
        parser.error("choose a new report path")
    os.environ["CHIMERA_BATCH_MODE"] = "lab"
    from chimera_tp.autopilot import OpsConfig
    from chimera_tp.dashboard import ChimeraDaemon
    from chimera_tp.platform.syntax_worker import shutdown

    with tempfile.TemporaryDirectory(prefix="source-mcp-capacity-") as temp:
        stage = Path(temp)
        roots = [(stage / f"project-{i}").resolve() for i in range(7)]
        manifests = [make_project(p) for p in roots]
        check(all(m == manifests[0] for m in manifests), "different path lists")
        cfg = OpsConfig(
            node_name="source-capacity", role="controller", dashboard_bind="127.0.0.1:0",
            daily_time="24:00", beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0,
            warp_port=-1, edge_proxy_port=-1, allowed_query_roots=[str(p) for p in roots],
            search_roots=[temp], edge_targets={}, phantom_enabled=False,
        )
        daemon = ChimeraDaemon(config=cfg, ops_dir=stage / "ops", auto_seed_on_empty=False).start()
        try:
            report = measure(daemon, roots, manifests[0])
        finally:
            shutdown()
            daemon.platform.agent_bus.close()
            daemon.close()
    print(json.dumps(report))
    if args.out:
        with args.out.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2)
            stream.write("\n")


if __name__ == "__main__":
    main()
