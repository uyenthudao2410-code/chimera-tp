"""Passive, search-loaded and historical observations of one running daemon.

Launch from a checkout on the same node as the daemon. The passive mode writes
one JSON line per sample and performs HTTP requests only at the two endpoints.
The active window runs the same workload as measure_agent_residency. History
reads numeric counters from Sentinel, never log text or endpoint contents.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time
import urllib.request


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _identity(process, epoch):
    with urllib.request.urlopen("http://127.0.0.1:9780/.well-known/chimera.json", timeout=6) as reply:
        beacon = json.load(reply)
    _check(beacon["ok"] and beacon["pid"] == process.pid and process.is_running(), "daemon PID changed")
    _check(Path(beacon["runtime_source_dir"]).name == epoch, "different release")


def _schedule(start, interval, count):
    for i in range(count):
        due = start + i * interval
        now = time.perf_counter()
        while now < due:
            time.sleep(due - now)
            now = time.perf_counter()
        yield i, now - start


def _memory(process):
    if sys.platform.startswith("linux"):
        lines = Path(f"/proc/{process.pid}/status").read_text().splitlines()
        values = {s.split(":")[0]: int(s.split()[1]) * 1024 for s in lines
                  if s.startswith(("VmRSS:", "VmHWM:", "RssAnon:", "VmSwap:", "RssFile:"))}
        return dict(rss=values["VmRSS"], peak=values["VmHWM"], private=values["RssAnon"],
                    swap=values["VmSwap"], file=values["RssFile"], handles=process.num_fds())
    if sys.platform == "win32":
        memory = process.memory_info()
        return dict(rss=memory.rss, peak=memory.peak_wset, private=memory.private,
                    swap=None, file=None, handles=process.num_handles())
    raise ValueError("requires Linux /proc or Windows working set counters")


def passive(process, epoch, count=1081, interval=30):
    """Read RSS, lifetime peak and private memory without touching caches or starting a worker."""
    _check(count >= 2 and 1 <= interval <= 120 and (count - 1) * interval <= 36000, "invalid duration")
    _identity(process, epoch)
    birth = process.create_time()
    for i, elapsed in _schedule(time.perf_counter(), interval, count):
        if i == count - 1:
            _identity(process, epoch)
        at = time.time_ns()
        _check(process.is_running(), "PID reused")
        memory = _memory(process)
        cpu = process.cpu_times()
        io = process.io_counters()
        threads = process.num_threads()
        _check(process.is_running(), "PID changed during sample")
        yield dict(i=i, at_ns=at, elapsed=round(elapsed, 6), birth=birth, pid=process.pid,
                   threads=threads, cpu=cpu.user + cpu.system,
                   read=io.read_bytes, write=io.write_bytes, **memory)


def active(process, epoch, *, policy_hash=None):
    """Record a ten minute load window and, on Linux, the protected service probes."""
    if __package__:
        from . import measure_agent_residency as observer
    else:
        import measure_agent_residency as observer

    _identity(process, epoch)
    linux = sys.platform.startswith("linux")
    if linux:
        if not __package__:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from chimera_tp.platform import peer_guard as guard

        root = guard.DEFAULT_ROOT
        if policy_hash:
            digest = hashlib.sha256((root / "policy.json").read_bytes()).hexdigest()
            _check(digest == policy_hash, "changed guest policy")
        policy = guard.launch_policy(root)
        _check(len(policy["service_urls"]) == 3, "missing protected service")
    output = dict(pid=process.pid, epoch=epoch, rows=[], guards=[], birth=process.create_time())
    start = time.monotonic()
    output["start"] = time.time()
    clock = time.perf_counter()
    for i, _ in _schedule(clock, 3, 201):
        row = observer.sample(process, epoch, i, start)
        # On Windows monotonic() can still be quantized to 15.625 ms.
        row["t"] = round(time.perf_counter() - clock, 3)
        cpu = process.cpu_times()
        io = process.io_counters()
        row.update(cpu=cpu.user + cpu.system, read=io.read_bytes, write=io.write_bytes,
                   threads=process.num_threads(), handles=process.num_fds() if linux else process.num_handles())
        output["rows"].append(row)
        if linux and i % 10 == 0:
            stats = guard._snapshot(policy, root)
            output["guards"].append(dict(i=i, temp=stats["temp_c"], load=stats["load1"],
                                         available=stats["available_ram_mib"], psi=stats["psi_some_avg10"],
                                         service_ms=list(stats["service_p95_ms"].values())))
    output["end"] = time.time()
    output["summary"] = observer.summarize(output["rows"])
    _identity(process, epoch)
    return output


_HISTORY_SQL = """
    SELECT ts_local,
           json_extract(summary_json, '$.resources.daemon_rss_bytes'),
           json_extract(summary_json, '$.resources.daemon_peak_rss_bytes'),
           json_extract(summary_json, '$.resources.daemon_private_bytes'),
           json_extract(summary_json, '$.elapsed_ms'),
           json_array_length(summary_json, '$.logs_scanned'),
           json_array_length(summary_json, '$.services')
      FROM scans
     WHERE ts_local >= ? AND ts_local < ?
     ORDER BY id
"""


def _read_scans(database, birth, stop):
    # Sentinel persists timestamps in the local timezone to whole seconds.
    # Both ends of the query are restricted to the same process lifetime.
    def stamp(t):
        return datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S")

    conn = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA cache_size=-192")
        rows = []
        for when, rss, peak, private, ms, logs, services in conn.execute(_HISTORY_SQL, (stamp(birth), stamp(stop))):
            at = datetime.datetime.strptime(when, "%Y-%m-%d %H:%M:%S").timestamp()
            rows.append(dict(at=int(at), rss=rss, peak=peak, private=private, scan_ms=ms, logs=logs, services=services))
        return rows
    finally:
        conn.close()


def history(process, epoch, database):
    """Return the first nine hours of Sentinel samples while the process is still running."""
    _check(sys.platform.startswith("linux"), "history requires the Linux server")
    _identity(process, epoch)
    birth = process.create_time()
    stop = birth + 32400
    _check(time.time() >= stop, "process is less than nine hours old")
    rows = _read_scans(database, birth, stop)
    _identity(process, epoch)
    return dict(epoch=epoch, pid=process.pid, birth=birth, stop=stop, rows=rows)


def main():
    import psutil

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("passive", "active", "history"))
    parser.add_argument("--epoch", required=True)
    parser.add_argument("--pid", required=True, type=int)
    parser.add_argument("--out", type=Path, help="new file, otherwise write to stdout")
    parser.add_argument("--samples", type=int, default=1081, help="passive sample count")
    parser.add_argument("--interval", type=int, default=30, help="seconds between passive samples")
    parser.add_argument("--policy-sha256", help="pin Linux guard policy during active observations")
    parser.add_argument("--database", type=Path, default=Path.home() / ".chimera_ops" / "sentinel.db")
    args = parser.parse_args()
    process = psutil.Process(args.pid)
    if args.out and args.out.exists():
        parser.error("output already exists")
    if args.mode == "passive":
        records = passive(process, args.epoch, args.samples, args.interval)
    elif args.mode == "active":
        records = (active(process, args.epoch, policy_hash=args.policy_sha256),)
    else:
        records = (history(process, args.epoch, args.database),)
    out = args.out.open("x", encoding="utf8", newline="\n") if args.out else sys.stdout
    try:
        for record in records:
            print(json.dumps(record, allow_nan=False, separators=(",", ":")), file=out, flush=True)
    finally:
        if args.out:
            out.close()


if __name__ == "__main__":
    main()
