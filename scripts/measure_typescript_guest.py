"""Compare the verified TypeScript compiler with/without V8 background tasks.

Call measure(ticket, recheck) inside a peer_guard.reserve context. The ticket
and recheck callback belong to the same running receiver. The comparison uses
fresh processes, identical bytes within each pair, and one source timestamp.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

MODES = ("default", "single")
SOURCE = b"export const n: number = 123;"
CONFIG = {
    "compilerOptions": {"strict": True, "skipLibCheck": True, "jsx": "preserve"},
    "include": ["*.tsx", "*.ts"],
}


def _pressure(path):
    line = path.read_text().splitlines()[0]
    assert line.startswith("some ")
    return int(line.split("total=")[1])


def _counters(group):
    stats = dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())
    return dict(
        usage_ms=int(stats["usage_usec"]),
        throttled_ms=int(stats["throttled_usec"]),
        host_psi_ms=_pressure(Path("/proc/pressure/cpu")),
        guest_psi_ms=_pressure(group / "cpu.pressure"),
    )


def _one(group, cage, root, source, mode, pair, recheck):
    from chimera_tp.omega_spine import typescript_gate as gate

    h = recheck()
    assert h["cgroup"] == "/" + group.relative_to("/sys/fs/cgroup").as_posix()
    assert h["limits"]["cpu_quota_pct"] == 100
    flag = {"CHIMERA_TYPESCRIPT_SINGLE_THREAD": "0" if mode == "default" else "1"}
    with patch.dict(os.environ, flag):
        argv, = gate.commands(shutil.which("node"), root, [source.name], check_types=True)
    assert argv.count("--single-threaded") == int(mode == "single")
    assert "--max-old-space-size=176" in argv
    before = _counters(group)
    start = time.perf_counter_ns()
    result = cage.spawn_caged(argv, cwd=root, timeout_s=25, bypass_cache=True,
                              use_singleflight=False, retain_result=False)
    elapsed = time.perf_counter_ns() - start
    after = _counters(group)
    done = recheck()
    assert done["cgroup"] == h["cgroup"] and done["limits"] == h["limits"]
    assert not result["timed_out"] and not result["singleflight_hit"]
    assert result["ok"] is (pair % 2 == 0)
    return dict(
        pair=pair, mode=mode, ms=elapsed / 1e6, pid=result["pid"], exit_code=result["exit_code"],
        single_threaded="--single-threaded" in argv,
        completed=gate.completed(argv, result["stdout"]), ts2322="TS2322" in result["stderr"],
        stamp=source.stat().st_mtime_ns, sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        pressure=[h["psi_some_avg10"]["cpu"], done["psi_some_avg10"]["cpu"]],
        **{key: (after[key] - before[key]) / 1000 for key in before},
    )


def summarize(points):
    return {
        mode: {key: statistics.median(p[key] for p in points if p["mode"] == mode)
               for key in ("ms", "usage_ms", "throttled_ms", "guest_psi_ms", "host_psi_ms")}
        for mode in MODES
    }


def check(data):
    points = data["points"]
    assert data["quota_pct"] == 100 and len(points) == data["pairs"] * 2
    assert len({p["stamp"] for p in points}) == 1
    assert len({p["pid"] for p in points}) == len(points)
    for index, p in enumerate(points):
        pair = index // 2
        ok = pair % 2 == 0
        expected = SOURCE if ok else SOURCE.replace(b"123", b"'x'")
        assert p["pair"] == pair and p["mode"] == MODES[(index + pair) % 2]
        assert p["single_threaded"] is (p["mode"] == "single")
        assert p["sha256"] == hashlib.sha256(expected).hexdigest()
        assert p["completed"] is ok and p["ts2322"] is not ok
        assert p["exit_code"] == (0 if ok else 2) and p["pid"] > 0
        assert 0 < p["ms"] < 25000 and 0 < p["usage_ms"] < 25000
        assert all(0 <= value < 25 for value in p["pressure"]) and len(p["pressure"]) == 2
        assert all(0 <= p[key] < 1e7 for key in ("throttled_ms", "host_psi_ms", "guest_psi_ms"))
    assert data["summary"] == summarize(points)


def measure(ticket, recheck, pairs=4):
    from chimera_tp.omega_spine.iron_cage import IronCage
    from chimera_tp.omega_spine.typescript_gate import VERSION
    from chimera_tp.platform import peer_guard

    if (not __debug__ or not sys.platform.startswith("linux") or not peer_guard.in_verified_slot()
            or not ticket["limits_verified"] or peer_guard.verified_cpu_quota_pct() != 100):
        raise RuntimeError("requires a verified Linux slot with a one-CPU quota")
    if not 2 <= pairs <= 40 or pairs % 2:
        raise ValueError("choose an even number of pairs between 2 and 40")
    group = Path("/sys/fs/cgroup") / ticket["health"]["cgroup"].lstrip("/")
    points = []
    with tempfile.TemporaryDirectory(dir="/dev/shm", prefix="chimera-compiler-") as tmp:
        root = Path(tmp)
        (root / "tsconfig.json").write_text(json.dumps(CONFIG), encoding="utf8")
        source = root / "calc.ts"
        source.write_bytes(SOURCE)
        stat = source.stat()
        cage = IronCage()
        try:
            for pair in range(pairs):
                for mode in MODES[::1 if pair % 2 == 0 else -1]:
                    source.write_bytes(SOURCE if pair % 2 == 0 else SOURCE.replace(b"123", b"'x'"))
                    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                    points.append(_one(group, cage, root, source, mode, pair, recheck))
                    assert source.stat().st_mtime_ns == stat.st_mtime_ns
                    assert not (root / "calc.js").exists()
        finally:
            cage.close()
    data = dict(compiler=VERSION, quota_pct=peer_guard.verified_cpu_quota_pct(),
                pairs=pairs, points=points, summary=summarize(points))
    check(data)
    return data
