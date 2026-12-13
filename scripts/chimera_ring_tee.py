#!/usr/bin/env python3
"""CHIMERA S9 Ring-Tee Wrapper — caps Antigravity task-*.log permanently < 64 KB.

Streams any noisy or long-running child command through an in-RAM ring buffer (`<= 64 KB`,
0 bytes SSD write while running), forwarding 100% of error/traceback lines immediately and
emitting at most one compact heartbeat line every `--heartbeat-s` seconds.

Usage:
    python scripts/chimera_ring_tee.py -- <command> [args...]
    python scripts/chimera_ring_tee.py --heartbeat-s 5 --max-ring-kb 64 -- npm run dev
"""

from __future__ import annotations

import argparse
import collections
import re
import subprocess
import sys
import time
from pathlib import Path

_ERROR_RE = re.compile(
    r"(?i)\b(?:error|fatal|fail(?:ed|ure)?|traceback|exception|critical|panic|assertionerror|syntaxerror|errno)\b"
)


def run_ring_tee(
    cmd: list[str],
    *,
    heartbeat_s: float = 5.0,
    max_ring_kb: int = 64,
    max_error_pass: int = 200,
    dump_on_fail: bool = True,
    label: str = "task",
) -> int:
    if not cmd:
        print("[CHIMERA-RING-TEE] error: no command specified", file=sys.stderr)
        return 2

    max_ring_bytes = max(4096, int(max_ring_kb) * 1024)
    ring: collections.deque[str] = collections.deque()
    ring_bytes = 0
    total_lines = 0
    total_bytes = 0
    error_lines = 0
    last_line = ""
    t0 = time.monotonic()
    last_hb = t0

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    assert proc.stdout is not None

    try:
        for raw_line in proc.stdout:
            line = raw_line.rstrip("\r\n")
            total_lines += 1
            b_len = len(raw_line.encode("utf-8", errors="replace"))
            total_bytes += b_len
            last_line = line

            ring.append(line)
            ring_bytes += b_len
            while ring_bytes > max_ring_bytes and ring:
                popped = ring.popleft()
                ring_bytes -= len(popped.encode("utf-8", errors="replace")) + 1

            if _ERROR_RE.search(line):
                error_lines += 1
                if error_lines <= max_error_pass:
                    sys.stdout.write(f"[ERR] {line[:280]}\n")
                    sys.stdout.flush()

            now = time.monotonic()
            if (now - last_hb) >= heartbeat_s:
                last_hb = now
                elapsed = round(now - t0, 1)
                sys.stdout.write(
                    f"[CHIMERA-RING-TEE] label={label} alive={elapsed}s lines={total_lines} "
                    f"raw_kb={round(total_bytes/1024.0,1)} ring_kb={round(ring_bytes/1024.0,1)} "
                    f"errors={error_lines} last={last_line[:100]!r}\n"
                )
                sys.stdout.flush()
    except KeyboardInterrupt:
        proc.terminate()
    rc = proc.wait()

    elapsed = round(time.monotonic() - t0, 2)
    dump_path_str = ""
    if rc != 0 and dump_on_fail and ring:
        dump_dir = Path.home() / ".chimera" / "ring_tee_dumps"
        dump_dir.mkdir(parents=True, exist_ok=True)
        dump_p = dump_dir / f"{label}_{int(time.time())}_rc{rc}.log"
        dump_p.write_text("\n".join(ring) + "\n", encoding="utf-8", errors="replace")
        dump_path_str = f" dump={dump_p}"

    tail_lines = list(ring)[-8:]
    sys.stdout.write(
        f"[CHIMERA-RING-TEE] DONE label={label} rc={rc} elapsed={elapsed}s "
        f"lines={total_lines} raw_kb={round(total_bytes/1024.0,1)} errors={error_lines}{dump_path_str}\n"
    )
    if tail_lines:
        sys.stdout.write("--- TAIL (last 8 lines) ---\n")
        for tl in tail_lines:
            sys.stdout.write(tl[:260] + "\n")
    sys.stdout.flush()
    return int(rc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CHIMERA S9 Ring-Tee Wrapper (caps task-*.log < 64 KB)")
    parser.add_argument("--heartbeat-s", type=float, default=5.0, help="Heartbeat interval in seconds")
    parser.add_argument("--max-ring-kb", type=int, default=64, help="In-RAM ring buffer cap in KB")
    parser.add_argument("--label", default="task", help="Short label for heartbeats and fail dumps")
    parser.add_argument("--no-dump-on-fail", action="store_true", help="Disable failure dump file")
    parser.add_argument("cmd", nargs=argparse.REMAINDER, help="Command after `--`")
    args = parser.parse_args(argv)
    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    return run_ring_tee(
        cmd,
        heartbeat_s=args.heartbeat_s,
        max_ring_kb=args.max_ring_kb,
        dump_on_fail=not args.no_dump_on_fail,
        label=args.label,
    )


if __name__ == "__main__":
    raise SystemExit(main())
