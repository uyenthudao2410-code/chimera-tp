"""Mutation tests for the raw C# A/B report, including missing proof and timing bias."""
import hashlib
import json
import math
import runpy
import statistics
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "docs/reports/CHIMERA_DOTNET_GRAPH_2026-12-14.json"


@pytest.fixture(scope="module")
def validators():
    return runpy.run_path(str(ROOT / "scripts/verify_dotnet_report.py"))


@pytest.fixture
def report():
    return json.loads(REPORT.read_text(encoding="utf-8"))


def test_published_numbers_match_every_edit(report):
    """Bind the readable summary to the full data file, including slow runs."""
    document = REPORT.with_suffix(".md").read_text(encoding="utf-8")
    assert hashlib.sha256(REPORT.read_bytes()).hexdigest() in document
    assert f"](./{REPORT.name})" in document
    assert report["release"]["commit"] in document
    for arm in ("baseline", "candidate"):
        durations = sorted(row["ms"] for session in report["ab"]["sessions"]
                           if session["arm"] == arm for row in session["rows"] if row["phase"] == "edit")
        assert len(durations) == 32
        under = sum(ms < 5000 for ms in durations)
        assert f"{under}/{len(durations)}" in document
        for value in (statistics.median(durations), durations[math.ceil(len(durations) * 0.95) - 1],
                      durations[-1]):
            assert f"{value / 1000:.3f}".replace(".", ",") in document
    for host in ("linux", "win"):
        values = report["after"][host]["summary"]["rss"]
        for key in ("median", "p95", "max"):
            assert f"{values[key]:.3f}".replace(".", ",") in document


def test_recorded_release(validators, report):
    assert validators["verify"](report) == report["ab"]["summary"]


@pytest.mark.parametrize("mutation", [
    "timestamp", "missing_direct", "empty_suite", "reused_result", "missing_sample",
    "not_an_edit", "compiled_none", "compiled_all", "no_worker", "wrong_assembly",
    "reordered", "no_test_command", "invented_speed", "over_budget", "incomplete_pair",
    "different_source", "missing_failing_test", "fixture_replaced", "missing_replay",
    "compiler_command", "worker_affinity", "eco", "job",
])
def test_reject_invalid_ab_even_after_recomputing_summary(validators, report, mutation):
    data = report["ab"]
    session = data["sessions"][1]
    assert session["arm"] == "candidate"
    edit = session["rows"][1]
    if mutation == "timestamp":
        edit["mtime_ns"] += 1
    elif mutation == "missing_direct":
        edit["tests"].remove("Direct.Tests/Direct.Tests.csproj")
    elif mutation == "empty_suite":
        edit["passed"][0] = 0
    elif mutation == "reused_result":
        edit["cache_hit"] = True
    elif mutation == "missing_sample":
        session["rows"].pop(1)
    elif mutation == "not_an_edit":
        edit["phase"] = "repeat"
    elif mutation == "compiled_none":
        edit["build"]["compiled"] = []
    elif mutation == "compiled_all":
        edit["build"]["compiled"] = session["rows"][0]["build"]["compiled"]
    elif mutation == "no_worker":
        session["worker_closed"] = False
    elif mutation == "wrong_assembly":
        edit["build"]["artifacts_sha256"] = session["rows"][0]["build"]["artifacts_sha256"]
    elif mutation == "reordered":
        data["sessions"].reverse()
    elif mutation == "no_test_command":
        edit["commands"].pop()
    elif mutation == "invented_speed":
        edit["ms"] = 0.01
    elif mutation == "over_budget":
        edit["ms"] = 5000
    elif mutation == "incomplete_pair":
        data["sessions"].pop()
    elif mutation == "different_source":
        for row in session["rows"]:
            if row["value"] == 3:
                row["source_sha256"] = "c" * 64
    elif mutation == "missing_failing_test":
        session["rows"][2]["ok"] = True
    elif mutation == "fixture_replaced":
        session["fixture_sha256"] = "0" * 64
    elif mutation == "missing_replay":
        edit["build"]["replay"] = "unchecked"
    elif mutation == "compiler_command":
        edit["commands"][0]["command"] = "msbuild.dll"
    elif mutation == "worker_affinity":
        edit["commands"][1]["affinity"] = True
    elif mutation == "eco":
        edit["commands"][1]["eco"] = True
    elif mutation == "job":
        edit["commands"][1]["job"] = False
    data["summary"] = validators["summarize"](data["sessions"])
    with pytest.raises(ValueError):
        validators["verify"](report)


@pytest.mark.parametrize("case", [
    "stale_passing_copy", "missing_reference", "stale_restore", "public_constant",
    "output_race", "source_race", "omit_result", "wrong_execution", "partial_consistent", "bad_counter", "foreign_assembly",
    "skipped_only_suite", "empty_suite", "compile_error", "real_runner_timeout",
    "stale_command", "stale_dll_pair", "stale_msbuild_pair", "stale_pdb", "pdb_bitflip",
    "during_compile", "external_race", "sdk_race", "partial_truncated", "duplicate_summary",
])
def test_cannot_relabel_the_expected_error(validators, report, case):
    control = next(row for row in report["controls"]["controls"] if row["control"] == case)
    control.update(error=None, expected_error=None, ok=True)
    with pytest.raises(ValueError):
        validators["verify"](report)


@pytest.mark.parametrize("field", [
    "peak", "rss", "pid", "hits", "files", "tools", "swap", "private", "cadence", "missing",
    "hook", "version", "rollback", "suite", "worker", "edit", "node", "live_time",
])
def test_reject_lost_health_or_live_evidence(validators, report, field):
    run = report["after"]["linux"]
    sample = run["rows"][10]
    values = dict(peak=80, rss=60, hits=0, files=0, tools=5, swap=1, private=50)
    if field in values:
        sample[field] = values[field]
    elif field == "pid":
        run["pid"] += 1
    elif field == "cadence":
        sample["t"] = 25
    elif field == "missing":
        run["rows"].pop()
    elif field == "hook":
        report["nodes"]["win"]["hook_sha256"] = ""
    elif field == "version":
        report["nodes"]["linux"]["epoch"] = report["baseline"]["epoch"]
    elif field == "rollback":
        report["nodes"]["linux"]["rolled_back"] = True
    elif field == "suite":
        report["live"]["rows"][2]["passed"] = [1, 1]
    elif field == "worker":
        report["live"]["worker_closed"] = False
    elif field == "edit":
        report["live"]["rows"][1]["ms"] = 5000
    elif field == "node":
        report["checks"]["linux"]["exit"] = 1
    elif field == "live_time":
        report["live"]["rows"][4]["mtime_ns"] += 1
    run["summary"] = validators["memory_summary"](run["rows"])
    with pytest.raises(ValueError):
        validators["verify"](report)


@pytest.mark.parametrize("fault", [
    "foreign_host_digest", "source", "override", "override_path", "wheel", "missing_check",
    "linux_tests", "overlay_epoch", "receipt_pid", "allocator", "live_compiler", "output_stamp",
    "stale_live_source", "coverage", "absent_js", "reused_node", "live_build_scope", "live_replay",
])
def test_reject_inconsistent_delivery(validators, report, fault):
    host = report["svhome_package"]
    node = report["nodes"]["linux"]
    js = report["replays"]["linux"]
    live = report["live"]["rows"]
    if fault == "foreign_host_digest":
        node["package_sha256"] = report["release"]["package_sha256"]
    elif fault == "source":
        report["release"]["manifest"][0][1] = "0" * 64
    elif fault == "override":
        host["unchanged_overrides"]["chimera_tp/apex_synergy.py"] = "0" * 64
    elif fault == "override_path":
        host["unchanged_overrides"]["chimera_tp/omega_spine/dotnet_graph.py"] = "1" * 64
    elif fault == "wheel":
        report["release"]["wheel"]["hook_sha256"] = "2" * 64
    elif fault == "missing_check":
        report["checks"]["win"]["groups"].pop("dotnet")
    elif fault == "linux_tests":
        report["checks"]["linux"]["groups"]["guarded"]["exit"] = 1
    elif fault == "overlay_epoch":
        node["epoch"] = report["release"]["epoch"]
    elif fault == "receipt_pid":
        node["receipt_pid"] += 1
    elif fault == "allocator":
        node["allocator_active"] = False
    elif fault == "live_compiler":
        live[1]["build"]["compiler_reused"] = False
    elif fault == "output_stamp":
        live[1]["build"]["artifacts_sha256"] = live[0]["build"]["artifacts_sha256"]
    elif fault == "stale_live_source":
        live[4]["source_sha256"] = live[0]["source_sha256"]
    elif fault == "coverage":
        js["kinds"].pop()
    elif fault == "absent_js":
        js["direct"].pop()
    elif fault == "reused_node":
        js["agent"][1]["cache_hit"] = True
    elif fault == "live_replay":
        live[1]["build"].pop("replay")
    elif fault == "live_build_scope":
        live[1]["build"]["compiled"] = ["Api"]
    with pytest.raises(ValueError):
        validators["verify"](report)


@pytest.mark.parametrize(("case", "field", "value"), [
    ("full_build_equivalence", "artifacts_sha256", "0" * 64),
    ("public_constant", "replay", "verified"),
    ("recover_stale_pdb", "compiler_reused", True),
    ("repair_same_timestamp", "compiled", []),
    ("add_source", "replay", "verified"),
    ("external_content_only", "compiled_count", 4),
    ("pinned_sdk_repeat", "sdk_source", "verified_layout"),
    ("unpinned_sdk", "compiler_reused", True),
])
def test_mutating_real_build_proof_is_detected(validators, report, case, field, value):
    row = next(r for r in report["controls"]["controls"] if r["control"] == case)
    row["build"][field] = value
    with pytest.raises(ValueError):
        validators["verify"](report)


@pytest.mark.parametrize("fault", [
    "missing_node", "wrong_csharp", "unchanged_js", "mtime", "new_worker", "skip_test",
    "no_build", "cold", "stale_assembly", "slow", "missing_baseline", "omitted_variant",
])
def test_mixed_run_requires_both_languages_and_both_routes(validators, report, fault):
    mixed = report["mixed"]
    rows = mixed["after"]["rows"]
    edit = rows[2]
    if fault == "missing_node":
        edit["suites"].pop("indirect.test.cjs")
    elif fault == "wrong_csharp":
        rows[3]["suites"]["Indirect.Tests/Indirect.Tests.csproj"] = 1
    elif fault == "unchanged_js":
        edit["source_sha256"][1] = rows[0]["source_sha256"][1]
    elif fault == "mtime":
        edit["mtime_ns"][1] += 1
    elif fault == "new_worker":
        edit["build"]["compiler_pid"] += 1
    elif fault == "skip_test":
        edit["cache_hit"] = True
    elif fault == "no_build":
        rows[5]["build"]["compiled"] = []
    elif fault == "cold":
        edit["build"]["compiler_reused"] = False
    elif fault == "stale_assembly":
        edit["build"]["artifacts_sha256"] = rows[0]["build"]["artifacts_sha256"]
    elif fault == "slow":
        edit["ms"] = 5000
    elif fault == "missing_baseline":
        mixed["before"]["rows"].pop()
    elif fault == "omitted_variant":
        report["replays"]["win"]["agent"].pop()
    with pytest.raises(ValueError):
        validators["verify"](report)


@pytest.mark.parametrize("key,value", [
    ("load1", 2), ("available_ram_mib", 3071), ("available_disk_mib", 14000),
    ("temp_c", 70), ("service_ms", [151]), ("psi", {"memory": 1, "io": 0, "cpu": 0}),
])
def test_guard_health_evidence(validators, report, key, value):
    report["checks"]["linux"]["admitted"][key] = value
    with pytest.raises(ValueError):
        validators["verify"](report)


@pytest.mark.parametrize("key", ["swap_max", "memory_high", "memory_max", "cpu_quota_pct", "tasks_max"])
def test_guard_limits_unchanged(validators, report, key):
    report["replays"]["linux"]["finished"]["limits"][key] += 1
    with pytest.raises(ValueError):
        validators["verify"](report)


@pytest.mark.parametrize("fault", ["repeat", "slow", "wrong_content", "unfinished", "post_js"])
def test_sustained_edits_are_measured(validators, report, fault):
    session = report["stability"]["agent"]
    if fault == "repeat":
        session["rows"].pop(-2)
    elif fault == "slow":
        session["rows"][3]["ms"] = 5000
    elif fault == "wrong_content":
        for row in session["rows"]:
            if row["value"] == 2:
                row["source_sha256"] = "a" * 64
    elif fault == "unfinished":
        session["worker_closed"] = False
    elif fault == "post_js":
        report["replays"]["win"]["agent"][-1]["ms"] = 5001
    with pytest.raises(ValueError):
        validators["verify"](report)


@pytest.mark.parametrize("fault", [
    "receiver", "prior_run", "consistent_fake_bytes", "trimmed_pair", "missing_admission",
])
def test_report_requires_original_coverage_and_fixture_bytes(validators, report, fault):
    if fault == "receiver":
        report["release"]["receiver_exact_files"] -= 1
    elif fault == "prior_run":
        report["intermediate"]["ab"]["sessions"][0]["rows"][1]["ms"] += 100000
    elif fault == "consistent_fake_bytes":
        for session in report["ab"]["sessions"]:
            for row in session["rows"]:
                row["bytes"] = 0
    elif fault == "trimmed_pair":
        ab = report["ab"]
        ab["pairs"] -= 1
        ab["sessions"] = ab["sessions"][:-4]
        ab["summary"] = validators["summarize"](ab["sessions"])
    elif fault == "missing_admission":
        report["admissions"].pop("promote")
    with pytest.raises(ValueError):
        validators["verify"](report)


@pytest.mark.parametrize("fault", [
    "startup", "priority", "worker", "hidden_probe", "live", "stability", "mixed",
    "misses", "history", "altered_history", "sweep", "policy", "optout", "targets",
    "timestamp", "transfer", "guard", "initial", "common",
    "observer", "clock", "rss_budget", "poll",
])
def test_sdk_proof_fallback_and_prior_misses(validators, report, fault):
    session = report["ab"]["sessions"][1]
    edit = session["rows"][1]
    history = report["history"]
    if fault == "startup":
        session["rows"][0]["build"]["sdk_source"] = "verified_layout"
    elif fault == "priority":
        edit["commands"][0]["priority"] = False
    elif fault == "worker":
        edit["compiler_priority"] = 32
    elif fault == "hidden_probe":
        edit["build"]["sdk_source"] = "cli"
    elif fault == "live":
        report["live"]["rows"][1]["build"].pop("sdk_source")
    elif fault == "stability":
        report["stability"]["direct"]["rows"][2]["build"].pop("sdk_source")
    elif fault == "mixed":
        report["mixed"]["after"]["rows"][1]["build"]["sdk_source"] = "cli"
    elif fault == "misses":
        history["misses"].pop()
    elif fault == "history":
        history["ab"]["sessions"].pop()
    elif fault == "altered_history":
        history["ab"]["sessions"][1]["rows"][1]["source_sha256"] = "a" * 64
    elif fault == "sweep":
        history["probe"][-1][1]["eco"] = 1
    elif fault == "policy":
        history["scheduler"][0]["mode"] = "inherited"
    elif fault == "optout":
        report["fallback"]["optout"][1]["commands"].pop()
    elif fault == "targets":
        report["fallback"]["custom_targets"][0]["passed"] = [1, 1]
    elif fault == "timestamp":
        report["fallback"]["optout"][2]["mtime_ns"] += 1
    elif fault == "transfer":
        report["transfer"]["rechecked_files"] -= 1
    elif fault == "guard":
        report["transfer"]["initial_admission"]["limits"]["swap_max"] = 1
    elif fault == "initial":
        report["transfer"]["initial_exit"] = 0
    elif fault == "observer":
        report["after"]["linux"]["windows"].pop()
    elif fault == "clock":
        report["after"]["linux"]["windows"][1]["interval"]["started"] += 1
    elif fault == "rss_budget":
        report["after"]["linux"]["criteria"]["rss_below"] = 70
    elif fault == "poll":
        report["after"]["linux"]["windows"][0]["interval"]["rechecks"].pop()
    elif fault == "common":
        report["linux_common"]["exit"] = 1
    with pytest.raises(ValueError):
        validators["verify"](report)


@pytest.mark.parametrize("fault", [
    "execution", "timestamp", "product", "compiler", "test", "suite", "status",
    "command", "rebuild", "worker", "wrong_route", "no_repeat", "reused",
])
def test_unchanged_build_still_needs_independent_test_evidence(validators, report, fault):
    data = report["freshness"]
    row = data["rows"][4]
    if fault == "execution":
        row["witness"] = data["rows"][3]["witness"]
    elif fault == "timestamp":
        row["mtime_ns"] += 1
    elif fault == "product":
        row["build"]["artifacts_sha256"] = "d" * 64
    elif fault == "compiler":
        row["build"]["compiler_pid"] += 1
    elif fault == "test":
        data["test_sha256"] = "0" * 64
    elif fault == "suite":
        row["suites"]["Indirect.Tests/Indirect.Tests.csproj"] = 2
    elif fault == "status":
        row.update(ok=True, error=None)
    elif fault == "command":
        row["commands"].clear()
    elif fault == "rebuild":
        row["build"]["compiled"] = ["Core"]
    elif fault == "worker":
        data["worker_closed"] = False
    elif fault == "wrong_route":
        row["route"] = "direct"
    elif fault == "no_repeat":
        data["rows"].pop(3)
    elif fault == "reused":
        row["cache_hit"] = True
    with pytest.raises(ValueError):
        validators["verify"](report)


@pytest.mark.parametrize("fault", ["startup_age", "new_process", "partial", "lost_js", "lost_dotnet"])
def test_report_reconciles_app_and_fixture_counts(validators, report, fault):
    linux = report["warm_apps"]["linux"]
    if fault == "startup_age":
        linux["ready"]["age_s"] = linux["samples"][-1]["age_s"]
    elif fault == "new_process":
        report["warm_apps"]["win"]["samples"][0]["pid"] += 1
    elif fault == "partial":
        linux["ready"]["apps"] -= 1
    else:
        kind = "batch" if fault == "lost_js" else "dotnet"
        row = next(r for r in report["replays"]["win"]["direct"] if r["kind"] == kind and r["ok"])
        row["target"] = row["target"][:1]
        row["tests"] = row["tests"][:1]
        row["passed"] = row["passed"][:1]
        assert validators["proof_matches"](report["replays"]["win"]["direct"],
                                            report["replays"]["win"]["kinds"])
    with pytest.raises(ValueError):
        validators["verify"](report)
