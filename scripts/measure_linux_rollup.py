"""Sample the page table, proc counters and service cgroup without disturbing the daemon.

Run as the owner of the daemon using Python 3 on Linux. One JSON record per
line goes to stdout. No daemon endpoints, cache flushing, allocations inside
the target or writes to procfs are needed. All memory quantities are bytes.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import time


_STATUS = ("VmRSS", "VmHWM", "RssAnon", "RssFile", "RssShmem", "VmSwap")
_ROLLUP = ("Rss", "Pss", "Private_Clean", "Private_Dirty", "Swap", "SwapPss")


def _fields(text, names):
    result = {}
    for line in text.splitlines():
        key, _, tail = line.partition(":")
        if key in names:
            value, unit = tail.split()
            if unit != "kB" or not value.isdecimal() or key in result:
                raise ValueError("unexpected memory field " + key)
            result[key] = int(value) * 1024
    if result.keys() != set(names):
        raise ValueError("missing required process counters")
    return result


def _group(proc):
    unified, = [line[3:] for line in (proc / "cgroup").read_text().splitlines() if line.startswith("0::")]
    root = Path("/sys/fs/cgroup")
    group = (root / unified.lstrip("/")).resolve(strict=True)
    if not group.is_relative_to(root) or group.name != "chimera-hyper-daemon.service":
        raise ValueError("expected the Chimera daemon user unit")
    return group


def _mappings(text):
    """Store only numeric totals. Never include process addresses, paths or raw maps."""
    ring = other = 0
    for block in re.split(r"(?m)^(?=[0-9a-f]+-[0-9a-f]+ )", text):
        if not block:
            continue
        header = block.splitlines()[0].split(maxsplit=5)
        swap = _fields(block, ("Swap",))["Swap"]
        if not swap:
            continue
        if len(header) == 6 and header[1] == "rw-s" and Path(header[-1]).name == "chimera_nixl_ring.bin":
            ring += swap
        else:
            other += swap
    return {"shared_ring_swap": ring, "other_mapping_swap": other}


def _start(proc):
    # The executable name may contain spaces or closing parentheses.
    return int((proc / "stat").read_text().rsplit(")", 1)[1].split()[19])


def measure(process, epoch, birth, samples, interval):
    if not (2 <= samples <= 600 and 1 <= interval <= 120 and interval * (samples - 1) <= 36000):
        raise ValueError("invalid duration")
    proc = Path("/proc") / str(process.pid)
    group = _group(proc)
    tick = _start(proc)
    if process.create_time() != birth or (proc / "cwd").resolve().name != epoch:
        raise RuntimeError("unexpected daemon")
    clock = time.perf_counter()
    cpu = time.process_time_ns()
    for i in range(samples):
        due = clock + i * interval
        while (delay := due - time.perf_counter()) > 0:
            time.sleep(delay)
        at_ns = time.time_ns()
        begin = time.perf_counter_ns()
        if not process.is_running() or tick != _start(proc) or group != _group(proc):
            raise RuntimeError("process or cgroup changed")
        status = _fields((proc / "status").read_text(), _STATUS)
        rollup = _fields((proc / "smaps_rollup").read_text(), _ROLLUP)
        mapping = {}
        if i in (0, samples - 1) or not i % 30:
            mapping = _mappings((proc / "smaps").read_text(encoding="utf-8", errors="replace"))
        cgroup = {name: int((group / name).read_text()) for name in
                  ("memory.current", "memory.peak", "memory.swap.current")}
        if not process.is_running() or _start(proc) != tick or (proc / "cwd").resolve().name != epoch:
            raise RuntimeError("daemon changed during sample")
        elapsed = time.perf_counter_ns() - begin
        yield dict(i=i, at_ns=at_ns, pid=process.pid, birth=birth, ticks=tick, elapsed_ns=elapsed,
                   cpu_ns=time.process_time_ns() - cpu, **status, **rollup, **mapping, **cgroup)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", required=True, type=int)
    parser.add_argument("--epoch", required=True)
    parser.add_argument("--birth", required=True, type=float)
    parser.add_argument("--samples", type=int, default=521)
    parser.add_argument("--interval", type=int, default=60)
    args = parser.parse_args()
    if not sys.platform.startswith("linux") or args.pid <= 1 or os.getpid() == args.pid:
        parser.error("expected the PID of the running Linux daemon")
    import psutil

    process = psutil.Process(args.pid)
    for point in measure(process, args.epoch, args.birth, args.samples, args.interval):
        print(json.dumps(point, separators=(",", ":"), allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
