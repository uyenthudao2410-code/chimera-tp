"""Replay the 2026-12-15 release evidence without starting a worker or a daemon.

This report covers a 50-minute window. The older nine-hour qualification
remains a separate protocol. The report checks evidence integrity separately
from performance goals, so measured deadline misses stay visible.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import check_dotnet_facts as facts
from scripts import measure_dotnet_cost as cost
from scripts import measure_sdk_workload as sdk
from scripts import measure_vstest_inventory as inventory
from scripts import measure_web_live as web
from scripts import verify_control_evidence as control
from scripts import verify_dotnet_report as graph
from scripts import verify_idle_evidence as idle
from scripts import verify_process_memory as memory
from scripts import verify_scope_performance as perf
from scripts.verify_adapter_evidence import check_adapter, check_freshness, check_runner, indexed_cold, valid_hash
from scripts.verify_compiler_start import project_commands
from scripts.verify_dotnet_report import require
from scripts.verify_scope_lab import check_rewrites
from scripts.verify_scope_performance import distribution, script_hash

REPORT = Path(__file__).resolve().parents[1] / "docs/reports/CHIMERA_VERIFIED_SCOPE_2026-12-15.json"
CODE = "b5571ceb3f1dd353549080f8f844c86783bbaad1"
TREE = "cc514f2f60e752aa2cccaad0a5bb1d9d879a2097"
PACKAGE = "293944e36a7b21c44b05100b97b55fd12355780e"
EPOCH = "infra_verified_catalog_20261215_v"
OLD, NEW = EPOCH + "61f", EPOCH + "62e"
NODES = {"linux": (3518992, 1797322992.45, 744, 11), "windows": (37396, 1797323067.5252671, 741, 13)}
MIB = 1 << 20


def _unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate key: " + key)
        result[key] = value
    return result


def _number(text):
    value = float(text)
    require(math.isfinite(value), "non-finite number")
    return value


def read(path=REPORT):
    return json.loads(Path(path).read_bytes(), object_pairs_hook=_unique,
                      parse_float=_number, parse_constant=_number)


def _encode(value, *, sort=True):
    return json.dumps(value, allow_nan=False, sort_keys=sort, separators=(",", ":")).encode()


def seal(value):
    return hashlib.sha256(_encode(value)).hexdigest()


def _code(data, nodes):
    require(data["head"] == CODE and data["tree"] == TREE and data["package_tree"] == PACKAGE
            and data["files"] == 89 and data["common_python"] == 366, "release tree")
    first, second = data["wheels"]
    require(first == second and first["python"] == 367 and first["files"] == 375
            and first["sha256"] == "a8cef6da1ce7b7628600eb9c2a91e0e59130734093e73cd7dc2e3572f9105610",
            "wheel identity")
    gate = data["gate"]
    require(gate["ok"] is True and gate["cache_hit"] is False and gate["jobs_ok"] == gate["jobs_total"] == 3
            and [r["id"] for r in gate["jobs"]] == ["lint", "compile", "focused"]
            and all(r["rc"] == 0 and r["ok"] is True and r["timed_out"] is r["skipped"] is False
                    for r in gate["jobs"]), "uncached verification jobs")
    store = data["cas"]
    require(store["ok"] is True and 0 <= store["linked"] <= store["count"] and not store["mismatches"],
            "release store")
    totals = {}
    for node in NODES:
        totals[node] = {}
        for flavor in ("common", "host"):
            rows = data["qa"][node][flavor]
            source = nodes[node]["package"] if flavor == "host" else data["common_sha256"]
            require(rows and len({r["group"] for r in rows}) == len(rows), "duplicate test group")
            for r in rows:
                require(r["tree"] == source and valid_hash(r["stdout_sha256"]) and r["exit"] == 0
                        and all(type(r[k]) is int and r[k] >= 0 for k in ("passed", "skipped", "subtests")),
                        "test batch")
            totals[node][flavor] = {k: sum(r[k] for r in rows) for k in ("passed", "skipped", "subtests")}
    return totals


def _passive(rows, identity, linux, current):
    # The reference trace stops at cutover. Keep all of it, and also compute
    # the first 50 minutes at a matched cadence of one reading per 30 seconds.
    length = 301 if current else (187 if linux else 184)
    period = 10 if current else 30
    require(len(rows) == length, "incomplete passive window")
    require(identity["birth"] <= rows[0]["at_ns"] / 1e9 < identity["birth"] + 60, "late sampler")
    for i, row in enumerate(rows):
        require(row["i"] == i and row["pid"] == identity["pid"] and row["birth"] == identity["birth"],
                "passive process identity")
        require(abs(row["elapsed"] - i * period) < 2
                and abs((row["at_ns"] - rows[0]["at_ns"]) / 1e9 - row["elapsed"]) < 2, "passive cadence")
        require(all(type(row[k]) is int and row[k] > 0 for k in ("rss", "peak", "threads", "handles")),
                "process counters")
        require(row["swap"] == 0 if linux else row["swap"] is None, "private swap")
        if i:
            require(all(row[k] >= rows[i - 1][k] for k in ("cpu", "read", "write")), "process reset")
    water = memory.high_water(((r["rss"], r["peak"]) for r in rows), linux)
    require(water["maximum"] < 80 * MIB, "daemon peak")
    rss = [r["rss"] / MIB for r in rows]
    metrics = distribution(rss)
    return dict(rss=metrics, matched=distribution(rss[:301:3] if current else rss[:101]),
                last10=distribution(rss[-(600 // period + 1):]), peak=water["maximum"] / MIB,
                at_or_above_60=sum(x >= 60 for x in rss), seconds=rows[-1]["elapsed"],
                max_threads=max(r["threads"] for r in rows), max_handles=max(r["handles"] for r in rows))


def _deployment(node, record):
    pid, birth, files, overlays = NODES[node]
    require(record["pid"] == pid and record["birth"] == birth and record["epoch"] == NEW
            and record["version"] == "18.0.0" and record["files"] == files and record["python"] == 367
            and record["overlays"] == overlays and record["limits"] == [64, 6]
            and record["ok"] is True and record["rolled_back"] is False, "rollout binding")
    after, before = record["post_sync"], record["previous"]
    require(before["epoch"] == record["prior"] == OLD and before["pid"] == record["previous_pid"] != pid
            and before["birth"] < before["at"] < birth <= record["at"] < after["at"], "cutover order")
    require(after["head"] == CODE and after["epoch"] == after["receipt_epoch"] == NEW
            and pid == after["pid"] == after["receipt_pid"] and after["birth"] == birth
            and valid_hash(record["manifest"]) and valid_hash(record["package"])
            and after["package"] == record["package"] and after["rtc"] is True and after["tools"] == 6,
            "post-sync receipt")
    linux = node == "linux"
    result = {}
    for tag, identity in (("61f", before), ("62e", record)):
        driven, samples = record["active"][tag], record["passive"][tag]
        require(driven["birth"] == identity["birth"] and driven["observer_sha256"] ==
                script_hash(Path(__file__).with_name("measure_scope_residency.py")), "active observer")
        active = control.check_observation(driven, linux, identity["epoch"], identity["pid"], current=True)
        passive = _passive(samples, identity, linux, tag == "62e")
        require(samples[0]["at_ns"] / 1e9 <= driven["start"] < driven["end"] < samples[-1]["at_ns"] / 1e9,
                "active window outside passive trace")
        result[tag] = dict(active=active, passive=passive)
    return result


def _rollup(rows, node):
    """Cross-check /proc/status, smaps_rollup and cgroup accounting at 10 s."""
    require(len(rows) == 301, "rollup duration")
    start = rows[0]["at_ns"]
    require(abs(start - node["passive"]["62e"][0]["at_ns"]) < 12e9, "observers not aligned")
    for i, r in enumerate(rows):
        fields = memory.MEM_FIELDS | memory.COUNTERS
        if i % 30 == 0:
            fields |= memory.MAP_FIELDS
        require(r.keys() == fields | {"birth"} and all(type(r[k]) is int and r[k] >= 0 for k in fields),
                "rollup fields")
        require(r["i"] == i and r["pid"] == node["pid"] and r["birth"] == node["birth"]
                and r["ticks"] == rows[0]["ticks"] > 0 and abs((r["at_ns"] - start) / 1e9 - i*10) < 2
                and 0 < r["elapsed_ns"] < 10e9, "rollup identity or cadence")
        if i:
            last = rows[i-1]
            require(r["cpu_ns"] >= last["cpu_ns"] and r["memory.peak"] >= last["memory.peak"]
                    and last["at_ns"] + last["elapsed_ns"] < r["at_ns"], "rollup reset")
        require(r["VmRSS"] == r["RssAnon"] + r["RssFile"] + r["RssShmem"]
                and 0 < r["VmRSS"] <= r["VmHWM"] < 80*MIB
                and 0 < r["Private_Clean"] + r["Private_Dirty"] <= r["Pss"] <= r["Rss"] < 80*MIB
                and 0 < r["memory.current"] <= r["memory.peak"], "page accounting")
        require(r["VmSwap"] == r["SwapPss"] == r["memory.swap.current"] == 0, "charged swap")
        if i % 30 == 0:
            require(r["shared_ring_swap"] == r["Swap"] and r["other_mapping_swap"] == 0, "mapping attribution")
    water = memory.high_water(((r["VmRSS"], r["VmHWM"]) for r in rows), True)
    return dict(rss=distribution(r["Rss"] / MIB for r in rows), status=distribution(r["VmRSS"] / MIB for r in rows),
                pss=distribution(r["Pss"] / MIB for r in rows), peak=water["maximum"] / MIB,
                cgroup_peak=rows[-1]["memory.peak"] / MIB, private_swap=0,
                shared_ring_kib=distribution(r["shared_ring_swap"] / 1024 for r in rows if "shared_ring_swap" in r),
                at_or_above_60=sum(r["Rss"] >= 60*MIB for r in rows))


def _sdk(record, identity):
    rows = record["rows"]
    require(record["script"] == script_hash(sdk.__file__) and record["epoch"] == identity["epoch"]
            and record["pid"] == identity["pid"] != record["client_pid"] and record["period"] == 3
            and len(rows) == 225 and 0 < record["source_mtime_ns"] <= record["first_ns"], "SDK origin")
    require([i for i, _ in record["checks"]] == [1, *range(19, 225, 20), 224]
            and all(n > 0 for _, n in record["checks"]), "SDK attachment")
    for i, row in enumerate(rows):
        proof = hashlib.sha256()
        for source in sdk.contents(i).values():
            proof.update(hashlib.sha256(source).digest())
        require(row["i"] == i and row["mode"] == ("replace" if i % 2 else "edit")
                and row["digest"] == proof.hexdigest() and row["operations"] == 6 and 0 < row["ns"] < 3e9
                and abs((row["at"] - record["first_ns"]) / 1e9 - i * 3) < 2, "SDK transaction")
    return dict(operations=sum(r["operations"] for r in rows), ms=distribution(r["ns"]/1e6 for r in rows))


def _raw(record, identity):
    rows = record["rows"]
    require(record["exit"] == 0 and record["epoch"] == NEW and record["pid"] == identity["pid"]
            and record["birth"] == identity["birth"] and len(rows) == 12 and valid_hash(record["test_sha256"]),
            "Linux read identity")
    require(len({r["mtime_ns"] for r in rows}) == 1 and len({r["source"] for r in rows}) == len(rows),
            "Linux rewrite sequence")
    for i, row in enumerate(rows):
        require(row["i"] == i and row["source"] == row["received"] and valid_hash(row["source"])
                and valid_hash(row["raw_sha256"]) and row["size"] == 11399 and row["request_ns"] > 0
                and row["memory"]["VmSwap"] == 0, "Linux content read")
    return distribution(r["request_ns"]/1e6 for r in rows)


def _cost(record, kind):
    releases = ("qa61f", "qa62b") if kind == "startup" else ("qa60a", "qa61c")
    require(record.get("contrast", "facts") == kind and record["pairs"] == 12
            and record["releases"] == dict(zip(cost.ARMS, releases, strict=True)), "cost comparison")
    # The original JSONL was written in insertion order, one LF after every run.
    raw = b"".join(_encode(r, sort=False) + b"\n" for r in record["runs"])
    require(hashlib.sha256(raw).hexdigest() == record["journal_sha256"], "cold-start journal")
    cost.verify(record)
    pairs = {}
    for run in record["runs"]:
        pairs.setdefault((run["pair"], run["route"]), {})[run["arm"]] = cost.cold_ms(run)
    require(len(pairs) == 24, "missing paired launch")
    return dict(faster=sum(r["candidate"] < r["baseline"] for r in pairs.values()),
                **{a: {k: r[k] for k in ("cold_ms", "cold_under_5s", "edit_ms", "edits_under_5s",
                                          "cpu_total_s", "processes", "sampled_peak_rss_mib")}
                   for a, r in record["summary"].items()})


def _facts(record):
    require(record["task"] == cost.TASK and record["fixture"] == perf.FIXTURE
            and record["release"] == "qa62b" and record["observer"] == script_hash(facts.__file__),
            "fact index identity")
    for name, row in zip(facts.CASES, record["rows"], strict=True):
        error = None
        if name in facts.BUILD_DAMAGE:
            error = "unverified_build"
        elif name in facts.TEST_DAMAGE:
            error = "no_tests_run"
        elif name.endswith("_race"):
            error = "inputs_changed"
        elif name in ("external", "indirect"):
            error = "tests_failed"
        require(row["case"] == name and row["cache_hit"] is False and row["error"] == error
                and row["ok"] is (error is None) and row["ns"] > 0, "fact verdict")
        build = row["build"]
        commands = project_commands(build, row["commands"])
        require([c[0] for c in commands[:2]] == ["--version", "msbuild.dll"]
                and build["compiler_reused"] is False, "fresh compiler")
        if name in facts.BUILD_DAMAGE:
            require(row["stage"] == "build" and len(commands) == 2 and not row["counts"]
                    and not row["witness"], "invalid build accepted")
            continue
        pid, = row["witness"]
        require(type(pid) is int and pid > 0, "missing test witness")
        fallback = name in facts.OTHER or name in ("reference", "assembly", "disabled")
        test_commands = commands[2:]
        if fallback:
            require(build["test_runner"] == "vstest" and [c[0] for c in test_commands] == ["vstest.console.dll"],
                    "unsupported test fallback")
        else:
            pids = {c[2] for c in test_commands}
            require(build["fact_index"] == "verified" and build["declared_facts"] == 3
                    and build["test_runner"] == "xunit_adapter" and [c[0] for c in test_commands] == ["exec"]*2
                    and len(pids) == 2 and pids == set(build["test_pids"]) and pid in pids, "adapter evidence")
        if name in facts.TEST_DAMAGE:
            require(row["stage"] == "test_evidence" and not row["counts"] and "inventory_sha256" not in build,
                    "incomplete test accepted")
        elif not name.endswith("_race"):
            extra = 2 if name == "theory" else int(name in facts.OTHER and name != "skip")
            failed = int(error is not None)
            require(row["counts"] == [[1, 0, 0], [2+extra-failed, failed, int(name == "skip")]], "fact totals")
    return len(record["rows"])


def _idle(record, tag):
    """Preserve the old verifier's last assertion, including a documented failure."""
    try:
        verified = idle.check_idle(record, "qa" + tag)
    except ValueError as exc:
        # Only this last gate follows validation of the full counterbalanced sequence,
        # worker lifetimes, raw test observations, damage controls and summaries.
        if str(exc) != "idle edit deadline":
            raise
        verified = None
    edits = [r["ms"] for run in record["runs"] if run["arm"] == "enabled"
             for r in run["rows"] if r["phase"] == "edit"]
    misses = sum(ms >= 5000 for ms in edits)
    require(len(edits) == 24 and (verified is None) == bool(misses), "idle result mismatch")
    return dict(transactions=sum(len(run["rows"]) for run in record["runs"]),
                exits=sum(r["closed"] is True for run in record["runs"] for r in run["rows"]),
                deadline_met=not misses, over_or_equal_5s=misses, metrics=record["summary"])


def _checks(evidence):
    qa = "qa62b"
    graph.check_controls(evidence["graph"], qa)
    graph.check_mixed(evidence["mixed"], qa, optimized=True)
    check_adapter(evidence["adapter"], qa, perf.FIXTURE)
    check_freshness(evidence["fresh"], qa, perf.FIXTURE)
    return dict(facts=_facts(evidence["facts"]), adapter=len(evidence["adapter"]["controls"]),
                graph=len(evidence["graph"]["controls"]), fresh=len(evidence["fresh"]["rows"]),
                mixed=len(evidence["mixed"]["rows"]),
                inventory=inventory.verify(evidence["inventory"], "qa62e", historical=False),
                ab=perf.check_ab(evidence["ab"], "qa60a", qa),
                scope=perf.check_scope(evidence["scope"], qa),
                retired=perf.check_retired_scope(evidence["retired"], "qa60a", qa))


def _live(evidence, windows):
    result = {}
    for tag in ("61f", "62e", "Quiet62e"):
        record = windows["previous"] if tag == "61f" else windows
        epoch, pid = record["epoch"], record["pid"]
        timings = idle.check_live_resume(evidence["dotnet"][tag], epoch, pid)
        result[tag] = dict(dotnet=timings, xray=check_rewrites(evidence["xray"][tag], epoch, live_pid=pid))
        if tag != "Quiet62e":
            result[tag]["sdk"] = _sdk(evidence["sdk"][tag], record)
    first, repeat = (evidence["dotnet"][tag]["rows"][0] for tag in ("62e", "Quiet62e"))
    require(first["mtime_ns"] < repeat["mtime_ns"] and first["build"]["compiler_pid"] !=
            repeat["build"]["compiler_pid"], "independent live runs")
    website = evidence["web"]
    require(website["epoch"] == NEW and website["pid"] == windows["pid"]
            and web.validate(website["rows"]) == website["count"] == 27, "web suite")
    return result


def _peer_web(record, linux):
    """Same source sequence as Windows, isolated Linux runtime in a guarded cgroup."""
    control.check_lease(record)
    require(record["epoch"] == NEW and record["package"] == linux["package"]
            and record["node"] == "v24.22.2" and record["isolated"] is True
            and record["fixture"] == script_hash(web.__file__)
            and len(record["guards"]) == len(record["rows"]) == 8, "Linux web fixture")
    for checkpoint in record["guards"]:
        graph.check_admission(checkpoint, False)
        require(len(checkpoint["service_ms"]) == 3, "incomplete service observation")
    require(web.validate(record["rows"]) == record["count"] == 27, "Linux web verdict")
    return record["count"]


def _trial_live(trial, index):
    """Six real MCP calls using the same isolated project and file timestamp."""
    pair, offset = divmod(index, 2)
    agent = (pair + offset) % 2 == 0
    require(trial["pair"] == pair and trial["route"] == ("agent" if agent else "direct"), "route order")
    start, end = trial["before"], trial["after"]
    for point in (start, end):
        require((point["pid"], point["birth"]) == NODES["windows"][:2]
                and 0 < point["rss"] <= point["peak"] < 80*MIB, "live daemon changed")
    rows = trial["rows"]
    require(len(rows) == 6 and len({r["mtime_ns"] for r in rows}) == 1, "foreground sequence")
    require(start["at"] / 1e9 < rows[0]["created"] < rows[-1]["created"] < end["at"] / 1e9
            and rows[-1]["created"] - rows[0]["created"] >= 42, "worker creation order")
    outputs = {}
    for i, row in enumerate(rows):
        info = row["build"]
        good = bool(i % 2)
        value = 3 if good else 2
        phase = "cold" if i == 0 else ("resume" if i == 5 else "edit")
        require(row["tool"] == ("chimera_hive_cortex" if agent else "chimera_commit_verify")
                and row["chained"] is (agent and i > 0) and row["phase"] == phase and row["i"] == i,
                "foreground call order")
        require(row["source_sha256"] == perf.INPUTS[value] and row["ok"] is good and row["cache_hit"] is False
                and row["error"] == (None if good else "tests_failed")
                and row["counts"] == {graph.DIRECT: [1, 0, 0], graph.INDIRECT: [int(good), int(not good), 0]},
                "foreground xUnit verdict")
        require(row["closed"] is (i >= 4) and (42 <= row["exit_s"] <= 52 if i >= 4 else "exit_s" not in row),
                "real worker retirement")
        perf._check_timing(row)
        if i == 5:
            idle._worker(info, True, cost.INVENTORY, "edit")
        else:
            graph.check_sdk(info, i == 0)
            indexed = indexed_cold(info, "graph" if not i else None)
            check_runner(info, adapter=bool(i) or indexed, inventory=cost.INVENTORY)
            compiled = ["Core"] if i else ["Api", "Core", "Direct.Tests", "Indirect.Tests"]
            require(row["created"] == rows[0]["created"]
                    and info["compiler_pid"] == rows[0]["build"]["compiler_pid"] > 0
                    and info["compiler_reused"] is bool(i) and info["product_receipt"] is bool(i)
                    and info["compiled"] == compiled and info["compiled_count"] == len(compiled)
                    and (info.get("replay") == "verified") == bool(i), "foreground build scope")
        digest = info["artifacts_sha256"]
        require(valid_hash(digest) and outputs.setdefault(value, digest) == digest, "unstable artifact")
    require(outputs[2] != outputs[3], "outputs unchanged despite indirect failure")


def _foreground(trials):
    require(len(trials) == 8, "incomplete 45-second trial series")
    for i, trial in enumerate(trials):
        _trial_live(trial, i)
        if i:
            require(trial["before"]["at"] > trials[i-1]["after"]["at"], "overlapping trials")
    result = {}
    for route in ("direct", "agent", "all"):
        rows = [r for t in trials if route == "all" or t["route"] == route for r in t["rows"]]
        result[route] = {}
        for phase in ("cold", "edit", "resume"):
            values = [r["ms"] for r in rows if r["phase"] == phase]
            result[route][phase] = dict(distribution(values), under_5s=sum(t < 5000 for t in values))
    return result


def _gateway(data):
    require(data["fixture"] == script_hash(Path(__file__).with_name("check_gateway_routes.py")),
            "gateway fixture")
    original = data["baseline"]
    require(original["ok"] is False and original["bound"] == 6 and
            all([hop[0] for hop in original["cases"][case]["visits"]] == list("ababab")
                for case in ("common", "b-only", "cold")), "missing forwarding loop control")
    for platform in NODES:
        record = data[platform]
        require(record["ok"] is True and record["bound"] == 6, "gateway fixture boundary")
        tests = record["cases"]
        require(all(t["ok"] is True for t in tests.values()), "gateway rejected")
        require(tests["common"]["visits"] == [["a", False, True]]
                and tests["common"]["delivered"] == [["a", "common"]]
                and tests["common"]["origin"] == "a", "local origin")
        require(tests["b-only"]["visits"] == [["a", False, True], ["b", True, True]]
                and tests["b-only"]["delivered"] == [["b", "b-only"]]
                and tests["b-only"]["origin"] == "b", "remote origin")
        require(tests["cold"]["visits"] == [["a", False, False], ["b", True, False]]
                and tests["cold"]["ids"] == ["a-only", "b-only"]
                and tests["returned"]["visits"] == [["a", True, False]]
                and tests["returned"]["ids"] == ["a-only"], "gateway discovery recursed")
    incident = data["incident"]
    require(len(incident) == 272 and all(r["i"] == i and 0 < r["rss"] <= r["peak"]
            for i, r in enumerate(incident)), "historical incident trace")
    return dict(threads=max(r["threads"] for r in incident), handles=max(r["handles"] for r in incident),
                peak=max(r["peak"] for r in incident) / MIB,
                visits={case: len(t["visits"]) for case, t in data["linux"]["cases"].items()})


def _order(rows, count, key):
    require(len(rows) == count * 2, "missing pair")
    for i, row in enumerate(rows):
        require(row[key] == cost.ARMS[(i // 2 + i) % 2], "A/B order")


def _lab(data):
    readings = data["reads"]
    require(len(readings) == 12, "missing Linux pair")
    values = {"61f": [], "62e": []}
    phases = [r["phase"] for r in readings[0]["marks"]]
    for i, run in enumerate(readings):
        tag = ("61f", "62e")[(i // 2 + i) % 2]
        require(run["release"] == EPOCH + tag and run["params"] == [0, 1] and run["replies"] == 14,
                "different guest workload")
        require([r["phase"] for r in run["marks"]] == phases and len(phases) == 18 and phases[-1] == "loop"
                and all(r["VmSwap"] == 0 and 0 < r["VmRSS"] <= r["VmHWM"] for r in run["marks"]),
                "guest RSS checkpoints")
        values[tag].append(run["marks"][-1]["VmRSS"] / 1024)
    result = dict(reads={k: distribution(v) for k, v in values.items()})
    result["reads"]["lower_pairs"] = sum(a > b for a, b in zip(*values.values(), strict=True))

    sync = data["sync"]
    require(sync["export_bytes"] == 736372 and valid_hash(sync["export_sha256"]), "sync fixture")
    _order(sync["trials"], 5, "version")
    hashes = set()
    for i, trial in enumerate(sync["trials"]):
        cold, warm = trial["passes"]
        require(trial["pair"] == i // 2 + 1 and (cold["pass"], warm["pass"]) == ("cold", "warm"),
                "sync sequence")
        for row in (cold, warm):
            require(row["fetched"] == row["stored"] == row["rows"] == 300 and row["wall_ms"] > 0,
                    "sync coverage")
            hashes.add(row["data_sha256"])
        require(cold["sqlite_changes"] == 300 and cold["wal_bytes"] > 0
                and cold["timestamps_sha256"] == warm["timestamps_sha256"]
                and warm["wal_bytes"] == warm["sqlite_changes"] == 0, "unexpected replay write")
    require(len(hashes) == 1 and valid_hash(next(iter(hashes))), "sync output drift")
    result["sync"] = {
        arm: {phase: distribution(t["passes"][i]["wall_ms"] for t in sync["trials"] if t["version"] == arm)
              for i, phase in enumerate(("cold", "warm"))}
        for arm in cost.ARMS
    }

    experiment = data["coedit"]
    _order(experiment["runs"], 8, "arm")
    _order(experiment["allocations"], 1, "arm")
    require(experiment["size"] == 24000 and experiment["fanout"] == 8000 and
            len({r["result"] for r in experiment["runs"] + experiment["allocations"]}) == 1,
            "co-edit result changed")
    result["coedit"] = {
        arm: dict(sweep_ms=distribution(r["cost"]["sweep"]/1e6 for r in experiment["runs"] if r["arm"] == arm),
                  peak_bytes=experiment["allocations"][i]["cost"]["sweep"])
        for i, arm in enumerate(cost.ARMS)
    }
    result["streaming"] = {}
    hashes = set()
    for i, arm in enumerate(("prior", "new")):
        batches = data["streaming"][arm]
        require(len(batches) == 4, "incomplete stream workload")
        for batch in batches:
            hashes.add(batch["sha256"])
            require(batch["size"] == 1543694 and len(batch["samples"]) == 16
                    and all(s["at_terminal"] == [i] and s["ns"] > 0 for s in batch["samples"]), "terminal event")
        samples = [s for b in batches for s in b["samples"]]
        result["streaming"][arm] = dict(ms=distribution(s["ns"]/1e6 for s in samples),
                                        peak_bytes=distribution(s["peak_bytes"] for s in samples))
    require(len(hashes) == 1 and valid_hash(next(iter(hashes))), "stream payload changed")
    return result


def summarize(evidence):
    """Derive both passing and failing outcomes from all observations."""
    require(__debug__, "run without -O, the original measurement tools use assertions")
    nodes = evidence["nodes"]
    require(nodes.keys() == NODES.keys() and nodes["windows"]["post_sync"]["schema_sha256"]
            == nodes["linux"]["post_sync"]["schema_sha256"]
            == "d3ade6ed0d87f39b2c59b7ddfb134ea2ef8f8fa6ecbbcbcf7d152581ac258019", "MCP catalog")
    require(evidence["rollup_script"] == memory.SAMPLER == script_hash(Path(__file__).with_name(
            "measure_linux_rollup.py")), "rollup source")
    window = {node: _deployment(node, nodes[node]) for node in NODES}
    rollup = _rollup(evidence["rollup"], nodes["linux"])
    linux = window["linux"]["62e"]
    traces = [linux["active"]["rss"], linux["passive"]["rss"], rollup["rss"], rollup["status"]]
    rss_goal = all(trace["median"] < 60 and trace["p95"] < 60 for trace in traces)
    return dict(qa=_code(evidence["code"], nodes), nodes=window, rollup=rollup, rss_goal_50min=rss_goal,
                costs={kind: _cost(evidence["costs"][kind], kind) for kind in ("facts", "startup")},
                checks=_checks(evidence), lab=_lab(evidence["lab"]), live=_live(evidence, nodes["windows"]),
                raw=_raw(evidence["raw"], nodes["linux"]), web=evidence["web"]["count"],
                web_linux=_peer_web(evidence["web_linux"], nodes["linux"]),
                foreground=_foreground(evidence["foreground"]), gateway=_gateway(evidence["gateway"]),
                idle={tag: _idle(evidence["idle"][tag], tag) for tag in ("62b", "62e")})


EVIDENCE_SHA256 = "5806d5862657e22e677da75e7af82413e47562f30a8f90ea159e77be9d0cddeb"


def verify(data):
    require(set(data) == {"schema", "evidence", "summary"} and type(data["schema"]) is int
            and data["schema"] == 1, "report schema")
    summary = summarize(data["evidence"])
    require(seal(data["evidence"]) == EVIDENCE_SHA256, "evidence differs from published observations")
    require(_encode(summary) == _encode(data["summary"]), "summary differs from recomputed values")
    return summary


def goals(summary):
    """Keep failed speed goals distinct from a damaged report."""
    real = summary["foreground"]["all"]
    first = summary["live"]["62e"]["dotnet"]
    followup = summary["live"]["Quiet62e"]["dotnet"]
    edits = [real["edit"], first["edit"], followup["edit"]]
    return dict(
        linux_rss_50min=summary["rss_goal_50min"],
        live_edit_under_5s=all(row["max"] < 5000 for row in edits),
        live_edit_p95_under_3s=all(row["p95"] < 3000 for row in edits),
        live_resume_under_5s=max(real["resume"]["max"], first["resume"], followup["resume"]) < 5000,
        accelerated_retirement_under_5s=summary["idle"]["62e"]["deadline_met"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", type=Path, default=REPORT)
    parser.add_argument("--require-targets", action="store_true",
                        help="exit 2 if any reported 62e performance target was missed")
    args = parser.parse_args()
    result = verify(read(args.path))
    targets = goals(result)
    print(json.dumps(dict(evidence_verified=True, all_targets_met=all(targets.values()),
                          targets=targets, foreground=result["foreground"]["all"])))
    return 2 if args.require_targets and not all(targets.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
