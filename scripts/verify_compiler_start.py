"""Check an independent startup compilation before checking the project commands.

Leave the raw trace intact. Both compact [name, status, optional pid] records
and the full job timeline are used by the regression fixtures.
"""
from __future__ import annotations

import math

ASSEMBLY = "059ccda44b272f5cf0419df29242e00bfe57c73b6617de75aa139d44cda2f52e"


def _check(condition, why):
    if not condition:
        raise ValueError("compiler startup: " + why)


def startup_pid(info):
    if "startup_probe" not in info:
        return None
    record = info["startup_probe"]
    _check(type(record) is dict and set(record) == {"pid", "sha256"}
           and record["sha256"] == ASSEMBLY, "unrecognised assembly")
    pid = record["pid"]
    _check(type(pid) is int and pid > 0 and pid != info["compiler_pid"]
           and pid not in info.get("test_pids", ()), "process identity")
    _check(info["sdk"] == "10.0.102" and info["sdk_source"] == "cli"
           and info["compiler_reused"] is False and info["product_receipt"] is False,
           "unexpected startup compilation")
    return pid


def project_commands(info, commands):
    """Require a one-to-one match between the startup receipt and its trace."""
    pid = startup_pid(info)
    if pid is None:
        # A warm compiler can legitimately issue a standalone csc replay.
        if info.get("compiler_reused") is False and info.get("product_receipt") is False:
            _check(all((c["command"] if isinstance(c, dict) else c[0]) != "csc.dll" for c in commands),
                   "missing startup receipt")
        return commands
    _check(len(commands) >= 3, "missing commands")
    full = isinstance(commands[0], dict)
    prefix = commands[:3]
    names = []
    for event in prefix:
        if full:
            name = event["command"]
            status = event["exit_code"]
        else:
            _check(type(event) is list and len(event) in (2, 3), "compact command")
            name, status = event[:2]
        _check(type(status) is int and status == 0, "failed command")
        names.append(name)
    _check(names[0] == "--version" and sorted(names[1:]) == ["csc.dll", "msbuild.dll"],
           "unexpected command order")
    index = names.index("csc.dll")
    entry = prefix[index]
    _check(sum((c["command"] if full else c[0]) == "csc.dll" for c in commands) == 1,
           "duplicate startup compilation")
    if full:
        _check(type(entry["pid"]) is int and entry["pid"] == pid and sum(c["pid"] == pid for c in commands) == 1,
               "wrong compiler client")
        _check(entry["job"] is True and entry["work_conserving"] is True
               and entry["priority"] is True and entry["singleflight_hit"] is False
               and entry["timed_out"] is False and entry["affinity"] is False
               and entry["eco"] is False, "execution boundary")
        start, end = entry["start_ms"], entry["end_ms"]
        _check(all(type(v) in (int, float) for v in (start, end, entry["ms"]))
               and 0 <= prefix[0]["end_ms"] <= start < end < math.inf
               and abs(end - start - entry["ms"]) < .002, "invalid wall time")
        _check(all(c["start_ms"] >= end for c in commands[3:]), "test started before probe exit")
    else:
        _check(all(len(c) == 3 and type(c[2]) is int and c[2] > 0 for c in commands),
               "missing compact PID")
        _check(entry[2] == pid and sum(c[2] == pid for c in commands) == 1, "wrong compact PID")
    return commands[:index] + commands[index + 1:]


def project_exits(info, commands):
    """Check fresh PIDs where recorded. Legacy transcripts only contain exits."""
    rows = project_commands(info, commands)
    _check(bool(rows) and all(type(c) is list and len(c) == len(rows[0]) and len(c) in (2, 3)
                             and type(c[1]) is int for c in rows), "compact trace")
    if len(rows[0]) == 3:
        pids = [c[2] for c in rows]
        _check(all(type(p) is int and p > 0 for p in pids)
               and len(set(pids)) == len(pids) and info["compiler_pid"] not in pids, "reused PID")
        _check(sorted(c[2] for c in rows if c[0] == "exec") == sorted(info.get("test_pids", ())),
               "unexpected test host")
    return [c[:2] for c in rows]
