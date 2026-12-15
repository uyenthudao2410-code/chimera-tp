"""Verify paired Roslyn retirement trials and a production-length idle cycle offline."""
from __future__ import annotations

import hashlib
import math
import sys
from pathlib import Path

if __package__:
    from . import measure_dotnet_idle as bench
    from .verify_adapter_evidence import FULL, check_runner, indexed_cold, valid_hash
    from .verify_dotnet_report import DIRECT, EXTRA_TEST, INDIRECT, check_live, check_sdk, require
    from .verify_scope_performance import FIXTURE, INPUTS, _check_timing, distribution, script_hash
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import measure_dotnet_idle as bench
    from verify_adapter_evidence import FULL, check_runner, indexed_cold, valid_hash
    from verify_dotnet_report import DIRECT, EXTRA_TEST, INDIRECT, check_live, check_sdk, require
    from verify_scope_performance import FIXTURE, INPUTS, _check_timing, distribution, script_hash


def _worker(info, resumed, inventory, phase, *, repair=False):
    check_sdk(info, True)
    size = info.get("resumed_receipt_bytes", 0)
    require(type(size) is int and (0 < size <= 256 * 1024 if resumed else size == 0),
            "invalid receipt size")
    require(info["product_receipt"] is resumed and info["sdk"] == "10.0.102"
            and info["scope_reused"] is False and info["projects"] == info["requested_projects"] == 4,
            "invalid idle scope")
    pid = info["compiler_pid"]
    require(type(pid) is int, "invalid compiler PID")
    if (resumed and phase == "external") or repair:
        require(pid == 0 and info["compiler_skipped"] == "verified_products", "unexpected compiler")
    else:
        require(pid > 0 and "compiler_skipped" not in info, "missing build worker")
    adapter = resumed and (phase not in {"damaged", "untrusted"} or repair)
    indexed = indexed_cold(info, None if resumed else "external")
    check_runner(info, adapter=adapter or indexed, inventory=inventory)
    compiled = (["Core"] if phase == "edit" else []) if adapter else FULL
    require(info["compiled"] == compiled and info["compiled_count"] == len(compiled)
            and info["reused_count"] == 4 - len(compiled), "unexpected compilation")
    require(info["forced"] == compiled, "dirty project count")
    require((info.get("replay") == "verified") is (adapter and phase == "edit"), "idle replay")
    require(("repair" in info) is repair, "wrong recovery evidence")
    if repair:
        require(info.get("recovery") == "verified_dependency_copy", "unverified dependency copy")
    elif resumed and phase in {"damaged", "untrusted"}:
        require(info.get("recovery") == "artifacts_changed", "missing SDK recovery")
    else:
        require("recovery" not in info, "unexpected recovery")


def _trial(run, idle_s, *, historical=False):
    rows = run["rows"]
    require(len(rows) == (7 if historical else 8), "idle sequence")
    stamps = (rows[0]["source_ns"], rows[0]["data_ns"])
    require(all(type(stamp) is int and stamp > 0 for stamp in stamps), "timestamps")
    inventory = rows[0]["build"]["inventory_sha256"]
    outputs = {}
    last_creation = 0.0
    for i, row in enumerate(rows):
        core, value = ((2, 2), (3, 3), (2, 2), (3, 3), (3, 2), (3, 3), (3, 3), (3, 3))[i]
        phase = ("cold", "edit", "edit", "edit", "external", "external", "damaged", "untrusted")[i]
        repair = not historical and run["repair_enabled"] and phase == "damaged"
        require(row["i"] == i and row["phase"] == phase and row["core"] == core
                and row["external"] == value and row["source_sha256"] == INPUTS[core]
                and (row["source_ns"], row["data_ns"]) == stamps, "idle input identity")
        require(row["witness"] == "23232333"[:i+1] and row["cache_hit"] is False, "idle external witness")
        good = core == value == 3
        require(row["ok"] is good and row["error"] == (None if good else "tests_failed")
                and sorted(row["tests"]) == [DIRECT, INDIRECT]
                and row["counts"] == {DIRECT: 1, INDIRECT: int(core == 3) + int(core == value)},
                "idle xUnit evidence")
        info = row["build"]
        if (run["enabled"] and phase == "external") or repair:
            require(row["launches"] == [] and all(row[k] is None for k in
                    ("created", "closed", "worker_rss_mib", "idle_exit_s")), "phantom launch")
        else:
            require(row["launches"] == [info["compiler_pid"]] and row["closed"] is True
                    and 0 < row["worker_rss_mib"] < math.inf
                    and last_creation < row["created"] < math.inf
                    and idle_s - .2 <= row["idle_exit_s"] < idle_s + 10, "idle worker lifetime")
            last_creation = row["created"]
        _check_timing(row)
        _worker(info, run["enabled"] and i > 0, inventory, phase, repair=repair)
        require(outputs.setdefault(core, info["artifacts_sha256"]) == info["artifacts_sha256"],
                "nondeterministic idle build")
        if phase in {"damaged", "untrusted"}:
            damage = row["damage"]
            require(damage["before"] == damage["after"] != damage["changed"]
                    and all(valid_hash(damage[k]) for k in ("before", "changed"))
                    and type(damage["mtime_ns"]) is int and damage["mtime_ns"] > 0, "damaged DLL")
            if not historical:
                require(type(damage["size"]) is int and 0 < damage["size"] <= 4 << 20, "copy size")
                require(("producer" in damage) is (phase == "untrusted"), "missing producer control")
            if repair:
                require(info["repair"] == dict(dependency="Core", consumer="Indirect.Tests",
                                               bytes=damage["size"], sha256=damage["before"],
                                               replaced_sha256=damage["changed"]), "unbound repair")
            if phase == "untrusted":
                producer = damage["producer"]
                require(producer["before"] == producer["after"] == damage["before"]
                        and producer["changed"] == damage["changed"] and producer["size"] == damage["size"]
                        and type(producer["mtime_ns"]) is int and producer["mtime_ns"] > 0,
                        "unproved compiler output recovery")
        else:
            require(row["damage"] is None, "unexpected file damage")
    require(outputs[2] != outputs[3], "unchanged outputs across two sources")


def check_idle(data, epoch):
    historical = epoch == "infra_verified_catalog_20261215_v59b"
    old_tool = "22f9d6d3d7872ba154ceb33a9084965008841dcf1b5a8afb1fe22a527c9e674e"
    previous_tool = "4d65002e098351989bc7cf3f3e07c81122d1441ee1c558ebf15a86db50153fc7"
    expected = previous_tool if epoch == "infra_verified_catalog_20261215_v60a" else script_hash(bench.__file__)
    require(data["epoch"] == epoch and data["fixture_sha256"] == FIXTURE
            and data["test_sha256"] == hashlib.sha256(EXTRA_TEST.encode()).hexdigest()
            and data["tool_sha256"] == (old_tool if historical else expected),
            "idle provenance")
    runs = data["runs"]
    arms = ("disabled", "enabled") if historical else ("disabled", "enabled", "rebuild")
    require(data["pairs"] == 4 and len(runs) == 8 * len(arms) and data["idle_s"] == .65,
            "paired idle coverage")
    observed = []
    for j, run in enumerate(runs):
        pair, index = divmod(j, 2 * len(arms))
        agent, offset = divmod(index, len(arms))
        start = 0 if historical else pair % len(arms)
        order = arms[start:] + arms[:start]
        arm = order[::-1 if (pair + agent) % 2 else 1][offset]
        require(run["pair"] == pair and run["enabled"] is (arm != "disabled")
                and run["route"] == ("agent" if agent else "direct"), "idle trial order")
        if not historical:
            require(run["arm"] == arm and run["repair_enabled"] is (arm == "enabled"), "repair opt-out")
        _trial(run, data["idle_s"], historical=historical)
        observed.append(dict(run, arm=arm))
    summary = {arm: bench.summarize(observed, arm) for arm in arms}
    require(data["summary"] == summary, "idle summary")
    for phase in ("edit", "external"):
        require(summary["enabled"][phase]["median"] < summary["disabled"][phase]["median"],
                "foreground regression after retirement")
    sizes = [row["build"]["resumed_receipt_bytes"] for run in runs if run["enabled"]
             for row in run["rows"][1:]]
    exits = sum(row["closed"] is True for run in runs for row in run["rows"])
    require(exits == (96 if historical else 152) and summary["enabled"]["external"]["launches"] == 0,
            "unverified retirements")
    if not historical:
        fixed = summary["enabled"]["damaged"]
        full = summary["rebuild"]["damaged"]
        require(fixed["launches"] == fixed["compiles"] == 0 and fixed["max"] < 5000
                and fixed["median"] < full["median"] and full["compiles"] == 32 and full["launches"] == 8
                and summary["enabled"]["untrusted"]["compiles"] == 32, "copy repair controls")
    require(summary["enabled"]["edit"]["max"] < 5000, "idle edit deadline")
    return dict(metrics=summary, receipt_bytes=distribution(sizes), exits=exits,
                transactions=sum(len(r["rows"]) for r in runs))


def check_live_resume(data, epoch, pid):
    check_live(data, epoch, pid)
    rows = data["rows"]
    require(42 <= data["idle_exit_s"] <= 52, "unexpected live retirement")
    inventory = rows[0]["build"]["inventory_sha256"]
    for i, row in enumerate(rows):
        indexed = indexed_cold(row["build"], None if i else "graph")
        check_runner(row["build"], adapter=i > 0 or indexed, inventory=inventory)
        _check_timing(row)
        require(row["source_sha256"] == INPUTS[row["value"]] and row["cache_hit"] is False,
                "live fixture differs")
    resumed = data["resume"]
    info = resumed["build"]
    _check_timing(resumed)
    _worker(info, True, inventory, "edit")
    require(resumed["worker_closed"] is True and 42 <= resumed["idle_exit_s"] <= 52 and
            0 < resumed["previous_created"] < resumed["created"] < math.inf, "live worker retirement")
    require(resumed["source_sha256"] == INPUTS[3] and resumed["mtime_ns"] == rows[0]["mtime_ns"]
            and info["artifacts_sha256"] == rows[1]["build"]["artifacts_sha256"], "live resume inputs")
    require(resumed["ok"] is True and resumed["error"] is None and resumed["cache_hit"] is False
            and 0 < resumed["ms"] < 5000 and resumed["counts"] == {DIRECT: 1, INDIRECT: 1},
            "failed live resume")
    return dict(cold=rows[0]["ms"], edit=distribution([r["ms"] for r in rows if r["phase"] == "edit"]),
                repeat=rows[3]["ms"], resume=resumed["ms"], exits=[data["idle_exit_s"], resumed["idle_exit_s"]])
