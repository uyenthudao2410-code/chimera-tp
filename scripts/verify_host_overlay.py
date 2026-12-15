"""Validate the interrupted first desktop observation and the replacement release.

No local overlay source is required to read the public report. Each of the
two overlay manifests is derived from the same validated Python inventory.
The real digest of the desktop files is distinct from their stale metadata.
"""
from __future__ import annotations

import math
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import verify_control_evidence as control
from scripts.measure_mcp_catalog import SCHEMA_SHA256
from scripts.verify_adapter_evidence import valid_hash
from scripts.verify_dotnet_report import require
from scripts.verify_scope_performance import distribution, script_hash
from scripts.verify_scope_release import fingerprint, tree

if __package__:
    from . import measure_host_forwarding as forwarding
    from .verify_scope_build import EPOCH, SERVICE, WATCHER
else:
    import measure_host_forwarding as forwarding
    from verify_scope_build import EPOCH, SERVICE, WATCHER

MANUAL = "infra_verified_catalog_20261215_v60b_longevity"
SHADOW = "infra_verified_catalog_20261215_v60c_bridge"
DESKTOP = "infra_verified_catalog_20261215_v60d_bridge"
DESKTOP_TREE = "8d967af19e998eb437094ad1cfe2822a099a1789d99ca3205e5e4424de202f7a"
SHADOW_TREE = "274996007f06e07088bf820f991231287d5f05527ebc4e6475ae8ea88ff809c8"
HOST_SOURCE = "9501e04a6ed579274d56a6bb35927b193bcb8e83a40584a44a5bea6eee8eec1e"
EARLIER_SOURCE = "4c47614993b6c3b2acebbb4b98df3668c41e5579a5271200410949545db98189"
MERGED = "652804104b23f1df3cf504cd41ed59c1876f684db0394b3d89eb181ddc978b12"
ANCHOR = "4cbfd4b737eb66562de7186b655e8a10748a30b26464a299ef40221977deff4c"
MEASURE = "5ac2c292c74f6a7a5d0e33649ade0740a80a4cefdd81d40203754338abf9183b"
GROUPS = "33cebcdf2fa469b70a5d7203952c76c91e24c21b4653249ebe6152d1378f6369"
SUBSTRATE = "chimera_tp/platform/substrate.py"
DESK = "chimera_tp/platform/hyper_desk.py"
DELTA = {SUBSTRATE, DESK, "chimera_tp/phantom_tunnel.py", "chimera_tp/platform/pulse_bus.py"}


def _standby(record, package, commit, *, first):
    source = EARLIER_SOURCE if first else HOST_SOURCE
    target = SHADOW_TREE if first else DESKTOP_TREE
    epoch = SHADOW if first else DESKTOP
    win = package["windows"]
    files = {**package["files"], **win["overrides"], **win["merged"]}
    require(record["baseline"] == record["donor_manifest"] == SERVICE == tree(files)
            and record["count"] == len(files) == 358 and record["unchanged"] == 354
            and record["commit"] == commit and record["parent"] == EPOCH, "desktop origin")
    require(set(record["files"]) == DELTA and all(record["files"][key] != files[key] for key in DELTA),
            "unexpected desktop changes")
    patched = {**files, **record["files"]}
    require(record["donor"] == MANUAL and tree(patched) == record["donor_tree"] == source,
            "incorrect running inventory")
    require(record["merged"] == MERGED and record["anchor_sha256"] == ANCHOR
            and tree({**patched, SUBSTRATE: MERGED}) == target, "desktop merge")
    release = record["release"]
    probe = release["verify"]
    require(release["ok"] is True and release["desired"] is None and probe["ok"] is True
            and release["epoch"] == probe["epoch"] == epoch and probe["mcp_tools_count"] == 6
            and release["tree_sha256"] == probe["tree_sha256"] == target
            and release["py_files"] == probe["py_files"] == len(files) and 0 < probe["ms"] < 12000,
            "standby import")
    require(release["binary_sha256"] == win["host"]["binary_sha256"]
            and release["has_chimera_genesis"] is True, "desktop native dependencies")


def _tests(groups):
    require(len(groups) == 13 and fingerprint({k:v["tests"] for k,v in groups.items()}) == GROUPS,
            "desktop regression scope")
    for row in groups.values():
        require(type(row["exit"]) is int and row["exit"] == 0 and valid_hash(row["stdout_sha256"])
                and all(type(row[k]) is int and row[k] >= 0 for k in ("passed", "skipped", "subtests"))
                and row["passed"] and 0 < row["s"] < 1200, "failed desktop suite")
    totals = {k:sum(d[k] for d in groups.values()) for k in ("passed", "skipped", "subtests")}
    require(totals == dict(passed=1236, skipped=26, subtests=112) and groups["longevity"]["passed"] == 9,
            "short desktop suite")
    return totals


def check_standbys(data, package, commit):
    first, second = data["shadow"], data["candidate"]
    _standby(first, package, commit, first=True)
    _standby(second, package, commit, first=False)
    require({**first["files"], DESK: second["files"][DESK]} == second["files"]
            and first["files"][DESK] != second["files"][DESK], "desktop update was not isolated")
    require(first["old_pid"] == second["old_pid"] == 21192 and first["pid"] == 34444
            and second["pid"] == 13052 and first["birth"] < first["at"] < second["birth"] < second["at"],
            "desktop replacement order")
    cases = data["forward"]
    require(set(cases) == {"a", "b", "c", "d"} and script_hash(forwarding.__file__) == MEASURE,
            "forwarding experiment")
    for key, epoch, source in (("a", EPOCH, package["windows"]["merged"][SUBSTRATE]),
                               ("b", MANUAL, first["files"][SUBSTRATE]),
                               ("c", SHADOW, MERGED), ("d", DESKTOP, MERGED)):
        sample = cases[key]
        require(sample["epoch"] == epoch and sample["source"] == source and sample["script"] == MEASURE
                and sample["denied"] is True, "argument source")
        forwarding.validate(sample["rows"], legacy=key == "b")
    return dict(discarded=_tests(data["shadow_tests"]), accepted=_tests(data["tests"]),
                preserved=357, verified_overlay_changes=4, forwarding_cases=12, denied=4)


def check_switch(data, original, endpoints):
    prepare, after = data["prepare"], data["roll"]
    source = data["candidate"]
    require(prepare["mode"] == "prepare" and prepare["watcher"] == after["watcher"] == WATCHER
            and prepare["candidate"] == after["tree"] == dict(sha256=DESKTOP_TREE, count=358, inputs=5),
            "wrong standby")
    require(after["ok"] is True and after["rolled_back"] is False and after["commit"] == original["commit"]
            and after["package"] == DESKTOP_TREE and after["rollback_epoch"] == EPOCH
            and after["epoch"] == DESKTOP and after["pid"] not in (source["pid"], original["pid"]),
            "desktop deployment")
    for point in (prepare["before"], after["before"]):
        require(point["source"] == MANUAL and point["donor"] == HOST_SOURCE and point["expected"] == SERVICE
                and point["desired"] == EPOCH and point["pid"] == source["pid"] == point["service"]["pid"]
                and point["birth"] == source["birth"] and point["service"]["active"] is True
                and point["service"]["epoch"] == MANUAL and point["service"]["session"] is True,
                "unmatched desktop task")
        require(point["findings"] == ["live:release_mismatch", "receipt:stale"]
                and point["receipt"] == dict(epoch=EPOCH, pid=original["pid"], state="stale", tree_bound=True),
                "missing interruption evidence")
        require(point["tools"] == 6 and point["schema_sha256"] == SCHEMA_SHA256
                and point["health_endpoints"] == endpoints, "missing host probes")
        require(point["children"] == point["busy"] == point["pty"] == point["unhandled"] == 0
                and 1 <= point["inflight"] <= 8 and point["active"] == 1
                and point["measured_busy"] == {"/api/pulse": 1} and point["draining"] is False, "busy receiver")
    require(source["at"] <= prepare["before"]["at"] <= after["before"]["at"] <= after["requested_at"]+.001
            and after["requested_at"] <= after["birth"] <= after["converged_at"] <= after["at"]+.001,
            "desktop chronology")


def check_interruption(point, original, donor):
    """Retain the stopped observation. It cannot count toward the full nine hours."""
    rows = point["trend"]
    require(len(rows) == 17 and rows[0]["at_ns"]/1e9 >= original["at"]
            and rows[-1]["at_ns"]/1e9 < donor["birth"] <= rows[-1]["at_ns"]/1e9 + 31,
            "incomplete interruption record")
    for i, row in enumerate(rows):
        require(row["i"] == i and row["pid"] == original["pid"] and row["birth"] == original["birth"]
                and type(row["at_ns"]) is int and 0 <= row["elapsed"] - i*30 < 30
                and abs((row["at_ns"]-rows[0]["at_ns"])/1e9-row["elapsed"]) < 15
                and 0 < row["rss"] <= row["peak"] < 80*control.MIB and 0 <= row["cpu"] < math.inf,
                "mismatched interrupted process")
        if i:
            require(all(row[k] >= rows[i-1][k] for k in ("cpu", "read", "write", "peak")),
                    "interrupted counter reset")
    traffic = control.check_traffic(point["traffic"], EPOCH, original["pid"])
    pressure = control.check_windows_pressure(point["pressure"], EPOCH, original["pid"])
    require(original["at"] < point["pressure"]["start"] < point["pressure"]["end"] < donor["birth"]
            and pressure["peak"] < 80, "pressure on wrong daemon")
    return dict(pid=original["pid"], count=len(rows), duration_s=rows[-1]["elapsed"],
                rss=distribution([r["rss"]/control.MIB for r in rows]), traffic=traffic, pressure=pressure)
