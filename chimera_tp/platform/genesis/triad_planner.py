"""Fail-closed advisory placement from signed membership telemetry. No dispatch."""
from __future__ import annotations

import math

from . import Rejected, fields, integer, label, number


_DEFAULT = {"os": "windows", "arch": "amd64", "required_tools": ["pytest"],
            "min_idle_s": 15.0, "max_cpu_pct": 35.0, "min_free_ram_gb": 4.0,
            "reserve_ram_gb": 2.5, "max_temp_c": 70.0, "min_cpu_threads": 5}


def _arch(value):
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(value, value)


def _profile(workload):
    if workload is not None:
        fields(workload, (), tuple(_DEFAULT))
    p = {**_DEFAULT, **(workload or {})}
    p["os"] = label(p["os"]).lower()
    p["arch"] = _arch(label(p["arch"]).lower())
    tools = p["required_tools"]
    if not isinstance(tools, list) or len(tools) > 32:
        raise Rejected("invalid_required_tools")
    p["required_tools"] = sorted({label(tool).lower() for tool in tools})
    # Overrides can tighten safety floors, not turn missing headroom into a fit.
    for key, low, high in (("min_idle_s", 15, 10**8), ("max_cpu_pct", 0, 35),
                           ("min_free_ram_gb", 4, 10**5), ("reserve_ram_gb", 2.5, 10**5),
                           ("max_temp_c", -100, 70)):
        p[key] = float(number(p[key], low, high, key))
    integer(p["min_cpu_threads"], 5, 4096, "min_cpu_threads")
    return p


def _measure(tensor, key, low, high):
    value = tensor.get(key)
    return value if type(value) in (int, float) and low <= value <= high and math.isfinite(value) else None


def plan_triad_offload(rows, workload=None):
    profile = _profile(workload)
    eligible, blocked = [], []
    for row in rows:
        if row.get("local"):
            continue
        t = row.get("tensor") or {}
        reasons = []
        if row.get("ring") != 1:
            reasons.append("not_ring_1")
        if row.get("online") is not True:
            reasons.append("offline")
        if str(t.get("os") or "").lower() != profile["os"]:
            reasons.append("abi_os_mismatch")
        if _arch(str(t.get("arch") or "").lower()) != profile["arch"]:
            reasons.append("abi_arch_mismatch")
        tools = t.get("tools")
        installed = {s.lower() for s in tools if isinstance(s, str)} if isinstance(tools, list) else set()
        missing = set(profile["required_tools"]) - installed
        if missing:
            reasons.append("missing_tools:" + ",".join(sorted(missing)))
        threads = _measure(t, "cpu_threads", 1, 4096)
        temp = _measure(t, "temp_c", -100, 300)
        ram = _measure(t, "free_ram_gb", 0, 10**5)
        cpu = _measure(t, "cpu_pct", 0, 100)
        idle = _measure(t, "idle_s", 0, 10**12)
        power = t.get("power")
        if threads is not None and threads < profile["min_cpu_threads"]:
            reasons.append("weak_cpu_threads")
        if temp is not None and temp >= profile["max_temp_c"]:
            reasons.append("thermal_guard")
        if ram is not None and ram < profile["reserve_ram_gb"]:
            reasons.append("ram_below_reserve")
        if ram is not None and ram < profile["min_free_ram_gb"]:
            reasons.append("ram_below_min")
        if cpu is not None and cpu > profile["max_cpu_pct"]:
            reasons.append("cpu_busy")
        if idle is not None and idle < profile["min_idle_s"]:
            reasons.append("peer_not_idle")
        if power == "battery":
            reasons.append("battery_power")
        if (None in (threads, temp, ram, cpu, idle) or not isinstance(tools, list)
                or power not in ("battery", "24x7", "daytime")):
            reasons.append("telemetry_incomplete")
        candidate = {"id": row["id"], "name": row.get("name"), "rtt_ms": _measure(row, "rtt_ms", 0, 10**8),
                     "free_ram_gb": ram, "cpu_pct": cpu, "cpu_threads": threads,
                     "idle_s": idle, "temp_c": temp, "blocked_reasons": reasons}
        (blocked if reasons else eligible).append(candidate)
    eligible.sort(key=lambda c: (c["rtt_ms"] if c["rtt_ms"] is not None else 1e6,
                                 -c["free_ram_gb"], c["cpu_pct"], -c["cpu_threads"], c["id"]))
    blocked.sort(key=lambda c: c["id"])
    return {"ok": True, "advisory_only": True, "dispatch_performed": False,
            "recommended": eligible[0] if eligible else None, "eligible": eligible,
            "blocked": blocked, "workload": profile}
