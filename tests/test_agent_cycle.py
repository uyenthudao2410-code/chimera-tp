"""Behavioral checks for the public MCP workflow, including its failure paths."""
import os
import sys

import pytest

from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
from chimera_tp.omega_spine.python_impact import impact
from chimera_tp.platform import peer_guard


@pytest.fixture
def app(tmp_path):
    root = tmp_path / "fixture"
    (root / "tests").mkdir(parents=True)
    (root / "pkg").mkdir()
    (root / "pkg/__init__.py").touch()
    (root / "pkg/core.py").write_text("def calc(x):\n    return x-1\n")
    (root / "pkg/api.py").write_text("from .core import (\n    calc as compute,\n)\n")
    (root / "tests/test_z.py").write_text(
        "from pkg.api import compute\ndef test_calc():\n    assert compute(2) == 3\n"
    )
    for i in range(7):
        (root / f"tests/test_a{i}.py").write_text("def test_unrelated():\n    pass\n")
    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    try:
        yield root, rt.mcp
    finally:
        rt.close()


def cycle(app, goal="inspect", **kwargs):
    root, mcp = app
    options = dict(repo=str(root), action="agent_cycle", conversation_id="case",
                   goal=goal, changed_files=["pkg/core.py"])
    options.update(kwargs)
    return mcp.call_tool("chimera_hive_cortex", options)


def test_agent_recovers_hidden_failure_and_reuses_only_fresh_evidence(app):
    if sys.platform.startswith("linux") and not peer_guard.in_verified_slot():
        assert cycle(app, "verify")["error"] == "guarded_build_required"
        return
    root, mcp = app
    cold = cycle(app, "verify", hypothesis="wrong sign")
    assert not cold["ok"] and cold["verify"]["exit_code"] == 1
    assert cold["plan"]["tests"] == ["tests/test_z.py"]
    assert cold["plan"]["evidence"][0]["path"] == ["pkg/core.py", "pkg/api.py", "tests/test_z.py"]
    assert cold["files_read"] == 3
    source = root / "pkg/core.py"
    metadata = source.stat()
    source.write_text("def calc(x):\n    return x+1\n")
    os.utime(source, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
    fixed = cycle(app, "verify", previous=cold["context_id"])
    assert fixed["ok"], fixed
    assert fixed["evidence"]["prior_hypothesis"] == "wrong sign"
    assert fixed["evidence"]["verified_after_change"]
    assert fixed["evidence"]["invalidated"] == ["pkg/core.py"]
    assert fixed["files_read"] == 1
    hot = cycle(app, "verify", previous=fixed["context_id"])
    assert hot["verify"]["cache_hit"] and hot["files_read"] == 0
    assert not hot["context"]
    review = cycle(app, "review")
    assert not review["promoted"]
    assert review["samples"] >= 3 and review["recent"][-1]["cache_hit"]


def test_session_boundaries_self_invalidation_and_missing_tests(app, monkeypatch):
    root, _ = app
    a = cycle(app)
    assert a["ok"] and not a["verify"]
    other = cycle(app, previous=a["context_id"], conversation_id="other")
    assert not other["resumed"] and other["files_read"] == a["files_read"]
    monkeypatch.setenv("CHIMERA_LOCAL_FIXTURE_MODE", "modified")
    b = cycle(app, previous=a["context_id"])
    assert b["evidence"]["environment_changed"]
    assert b["files_read"] == 0
    assert not cycle(app, changed_files=["../elsewhere.py"])["ok"]
    assert not cycle(app, goal="unknown")["ok"]
    (root / "tests").rename(root / ".held")
    result = cycle(app, goal="verify")
    assert not result["ok"] and result["error"] in ("no_tests_selected", "guarded_build_required")


def test_cycle_detection_relative_imports_selection_limit_and_deletion(app):
    root, _ = app
    (root / "pkg/core.py").write_text("from . import api\n")
    (root / "tests/test_b.py").write_text("import pkg.core as core\n")
    plan = impact(root, ["pkg/core.py"], limit=1)
    assert plan["matched"] == 2 and plan["tests"] == ["tests/test_b.py"]
    assert "test_limit" in plan["warnings"]
    plan = impact(root, ["pkg/core.py"], previous_failures=["tests/test_z.py"], limit=1)
    assert plan["tests"] == ["tests/test_z.py"]
    (root / "pkg/core.py").unlink()
    assert impact(root, ["pkg/core.py"])["matched"] == 2
    (root / "pkg/api.py").write_text("class Other: pass\n")
    plan = impact(root, ["pkg/core.py"])
    assert plan["tests"] == ["tests/test_b.py"]


def test_exact_name_wins_over_fanout_even_when_imported_indirectly(app):
    root, _ = app
    for i in range(30):
        (root / f"tests/test_a{i}.py").write_text("from pkg.api import compute\n")
    direct = root / "tests/test_core.py"
    direct.write_text("from pkg.api import compute\n")
    plan = impact(root, ["pkg/core.py"], limit=1)
    assert plan["matched"] == 32
    assert plan["tests"] == ["tests/test_core.py"]
    assert plan["evidence"][0]["path"] == ["pkg/core.py", "pkg/api.py", "tests/test_core.py"]
    assert impact(root, ["pkg/core.py"], limit=1, previous_failures=["tests/test_z.py"])["tests"] == [
        "tests/test_z.py"]
    direct.write_text("# black box test without a visible import\n")
    assert impact(root, ["pkg/core.py"], limit=1)["tests"] == ["tests/test_core.py"]


def test_previously_red_test_stays_in_plan_after_import_disappears(app):
    root, _ = app
    (root / "tests/test_a1.py").write_text("from pkg.core import calc\n")
    (root / "pkg/api.py").write_text("def compute(): pass\n")
    p = impact(root, ["pkg/core.py"], previous_failures=["tests/test_z.py"], limit=1)
    assert p["tests"] == ["tests/test_z.py"]
    assert p["evidence"][0]["reason"] == "prior_failure"
    (root / "tests/test_z.py").unlink()
    p = impact(root, ["pkg/core.py"], previous_failures=["tests/test_z.py"], limit=1)
    assert p["tests"] == ["tests/test_a1.py"] and "prior_test_missing" in p["warnings"]


def test_disappearing_failed_test_is_not_a_verified_repair(app):
    if sys.platform.startswith("linux") and not peer_guard.in_verified_slot():
        pytest.skip("requires guarded execution")
    root, _ = app
    failed = cycle(app, "verify")
    assert not failed["ok"] and failed["evidence"]["failure"]["tests"] == ["tests/test_z.py"]
    (root / "tests/test_z.py").unlink()
    retry = cycle(app, "verify", previous=failed["context_id"])
    assert not retry["ok"] and not retry["evidence"]["verified_after_change"]
    assert retry["error"] == "prior_tests_not_verified"
    again = cycle(app, "verify", previous=retry["context_id"])
    assert not again["ok"] and again["error"] == "prior_tests_not_verified"


def test_import_scanner_ignores_prose_and_reuses_wide_modules(app):
    root, _ = app
    (root / "pkg/doc.py").write_text(
        '"""\nfrom the model to the caller.\n"""\n' +
        "\n".join(f"import module_{i}" for i in range(180)))
    (root / "tests/test_extra.py").write_text("from pkg.core \\\n    import calc\n")
    plan = impact(root, ["pkg/core.py"])
    assert "tests/test_extra.py" in plan["tests"]
    assert "unparsed_imports" not in plan["warnings"]
    assert impact(root, ["pkg/core.py"])["reparsed"] == 0


def test_actual_fallback_no_longer_stops_at_first_six_tests(app):
    root, mcp = app
    result = mcp.call_tool("chimera_commit_verify", {
        "repo": str(root), "changed_files": ["pkg/core.py"], "offload": "local",
    })
    assert result["selection"]["tests"] == ["tests/test_z.py"]
    assert not result["ok"] and result["exit_code"] == 1


def trial_setup(app):
    root, _ = app
    (root / "pkg/core.py").write_text("def calc(x):\n    return x+1\n")
    (root / "oracle.py").write_text(
        "import json,sys\nfrom pkg.core import calc\n"
        "x=int(sys.argv[1])\nv=calc(x)\n"
        "print(json.dumps(dict(value=v, assertion=True, **{'pass': v==3 if x==2 else True})))\n"
    )

    def variant(name, new):
        return dict(name=name, edits=[dict(path="pkg/core.py", old="x+1", new=new)])

    return dict(oracle_cmd=[sys.executable, "-B", "-S", "oracle.py", "2"],
                holdout_cmd=[sys.executable, "-B", "-S", "oracle.py", "5"],
                candidates=[variant("equivalent", "1+x"), variant("overfit", "3")],
                mutations=[variant("wrong", "x-1")])


def _mock_trial_runs(monkeypatch, **candidate_peaks):
    from chimera_tp.omega_spine import agent_trials

    peaks = {name: iter(values) for name, values in candidate_peaks.items()}
    calls = []

    def fake_run(tournament, repo, specs, oracle, holdout, timeout):
        calls.append([item["name"] for item in specs])
        valid = {"pass": True, "value": 42}
        rows = {}
        for spec in specs:
            name = spec["name"]
            if name == "wrong":
                row = {"exit_code": 1, "raw_metric": {"pass": False, "assertion": True}}
            else:
                row = {"pass": True, "holdout_verified": True, "raw_metric": valid,
                       "holdout_report": {"raw_metric": valid}, "elapsed_ms": 100}
            row["peak_rss_mib"] = next(peaks[name]) if name in peaks else 40.0
            rows[name] = row
        return rows

    monkeypatch.setattr(agent_trials, "_run", fake_run)
    return calls


def test_trial_contract_stops_unproductive_candidates_and_rejects_invalid_limits(app, monkeypatch):
    import json
    from chimera_tp.omega_spine import agent_trials
    from chimera_tp.platform import process_memory

    opts = trial_setup(app)
    opts["rounds"] = 8
    opts["candidates"] = opts["candidates"][:1]
    limits = dict(max_files=1, rss_mib=80, min_gain_pct=5)
    root = app[0]
    monkeypatch.setattr(process_memory, "current_peak_rss_mib", lambda: 150.0)
    calls = _mock_trial_runs(monkeypatch)

    def run(content, changed=None):
        return agent_trials.trial(None, root, changed or ["pkg/core.py"], dict(opts, content=content))

    contract = json.dumps(limits)
    assert run(contract, ["pkg/api.py", "pkg/core.py"])["error"] == "trial_file_budget"
    for broken in ("[]", " " * 1025, json.dumps(dict(limits, min_gain_pct=True)),
                   json.dumps(dict(limits, rss_mib=81))):
        assert run(broken)["error"] == "invalid_trial_contract"
    assert calls == []
    result = run(contract)
    assert result["ok"] and not result["promoted"]
    assert result["rounds"] == 3 and result["requested_rounds"] == 8
    assert result["results"][0]["reason"] == "three_rounds_below_gain_floor"
    assert not result["review"] and len(calls) == 5


@pytest.mark.parametrize("peaks", [
    (80.0,),
    (None,),
    (0.0,),
    (40.0, 85.0),
    (12.5, 45.0, 95.0),
])
def test_trial_stops_on_first_invalid_candidate_peak_rss(app, monkeypatch, peaks):
    import json
    from chimera_tp.omega_spine import agent_trials
    from chimera_tp.platform import process_memory

    monkeypatch.setattr(process_memory, "current_peak_rss_mib", lambda: 20.0)
    calls = _mock_trial_runs(monkeypatch, overfit=peaks)
    opts = trial_setup(app)
    opts["rounds"] = 8
    opts["content"] = json.dumps(dict(max_files=1, rss_mib=80, min_gain_pct=5))

    result = agent_trials.trial(None, app[0], ["pkg/core.py"], opts)

    assert not result["ok"] and not result["promoted"]
    assert result["error"] == "trial_peak_rss_unavailable_or_over_budget"
    assert sum("overfit" in batch for batch in calls) == len(peaks)


def test_trial_memory_budget_is_independent_per_candidate():
    from chimera_tp.omega_spine.agent_trials import _check_memory

    contract = {"rss_mib": 50}
    rows = [{"peak_rss_mib": peak} for peak in (12.5, 45.0, 95.0)]
    _check_memory(contract, rows[:2])  # Each fits even though their sum exceeds 50 MiB.
    with pytest.raises(ValueError, match="trial_peak_rss_unavailable_or_over_budget"):
        _check_memory(contract, rows)
    _check_memory(contract, rows[:2])


def test_spawn_caged_reports_child_peak_rss(tmp_path):
    import math
    from chimera_tp.omega_spine.iron_cage import IronCage

    result = IronCage().spawn_caged(
        [sys.executable, "-B", "-c", "x = bytearray(2 * 1024 * 1024); print('ok')"],
        cwd=tmp_path,
    )

    assert result["ok"], result
    assert result["stdout"].strip() == "ok"
    peak = result["peak_rss_mib"]
    assert isinstance(peak, float) and math.isfinite(peak) and peak > 0


def test_posix_caged_process_captures_wait4_via_internal_poll(monkeypatch):
    import os
    from types import SimpleNamespace
    from chimera_tp.omega_spine.iron_cage import _PosixCagedProcess

    calls = []

    def fake_wait4(pid, flags):
        calls.append((pid, flags))
        return pid, 0, SimpleNamespace(ru_maxrss=24576)

    monkeypatch.setattr(os, "wait4", fake_wait4, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    proc = object.__new__(_PosixCagedProcess)
    proc.pid = 4242
    proc.returncode = None
    proc._handle_exitstatus = lambda sts: setattr(proc, "returncode", sts)

    def fake_super_poll(self, _deadstate=None, _waitpid=None, **kwargs):
        pid, sts = _waitpid(self.pid, 1)
        if pid == self.pid:
            self._handle_exitstatus(sts)
        return self.returncode

    monkeypatch.setattr(_PosixCagedProcess.__mro__[1], "_internal_poll", fake_super_poll)
    assert proc._internal_poll() == 0
    assert calls == [(4242, 1)]
    assert proc.peak_rss_mib == 24.0


def test_isolated_trials_reject_overfit_and_never_promote(app):
    opts = trial_setup(app)
    result = cycle(app, "trial", **opts)
    if sys.platform.startswith("linux") and not peer_guard.in_verified_slot():
        assert result["error"] == "guarded_build_required"
        return
    assert result["ok"], result
    assert not result["promoted"] and result["review"] == []
    assert result["mutation"]["killed"] == ["wrong"]
    rows = {r["name"]: r for r in result["results"]}
    assert rows["equivalent"]["equivalent"]
    assert rows["overfit"]["reason"] == "output_mismatch"
    assert "x+1" in (app[0] / "pkg/core.py").read_text()
    assert "tournament_id" not in result


def test_mutation_and_baseline_must_be_meaningful(app):
    opts = trial_setup(app)
    if sys.platform.startswith("linux") and not peer_guard.in_verified_slot():
        assert not cycle(app, "trial", **opts)["ok"]
        return
    opts["mutations"][0]["edits"][0]["new"] = "1+x"
    assert cycle(app, "trial", **opts)["error"] == "mutation_gate_failed"
    opts["mutations"][0]["edits"][0]["new"] = "x+"
    assert cycle(app, "trial", **opts)["error"] == "mutation_gate_failed"
    (app[0] / "oracle.py").write_text(
        "print('{\"pass\":true,\"value\":7}')\nraise SystemExit(1)\n")
    assert cycle(app, "trial", **opts)["error"] == "baseline_failed"


def test_budget_or_changed_overlay_never_silently_passes_contracts(app, monkeypatch):
    import subprocess
    from chimera_tp.omega_spine import contract_gate as gate

    root, mcp = app
    (root / "lib.py").write_text("# note\n" * 6000 + "def f(n): pass\n")
    caller = "from lib import f\nf(number=1)\n"
    r = gate.check_python_contracts(root, {"caller.py": caller})
    assert r["isolated"] and r["errors"][0]["code"] == "INVALID_KWARG"
    good = gate.check_python_contracts(root, {"caller.py": caller, "lib.py": "def f(number): pass\n"})
    assert good["ok"] and not good.get("isolated")
    assert not gate.python_syntax("return 1\n", "a.py")["ok"]

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("worker", 1)

    monkeypatch.setattr(gate.subprocess, "run", timeout)
    result = mcp.call_tool("chimera_atomic_patch", dict(
        repo=str(root), contract_gate="strict", edits=[dict(path="caller.py", content=caller)]))
    assert not result["ok"] and result["stage"] == "contract_gate"
    assert not (root / "caller.py").exists()


def test_contract_rebinding_does_not_leak_between_branches_or_functions(tmp_path):
    from chimera_tp.omega_spine.contract_gate import check_python_contracts

    src = """
class Reader:
    def read(self): pass
class Writer:
    def write(self): pass

def produce(flag):
    if flag:
        return external_source()
    return {"data": 0}

def run(flag):
    if flag:
        engine = Reader()
        engine.read()
    else:
        engine = Writer()
        engine.write()
    engine = Reader()
    engine = unknown()
    engine.write()
    data = produce(flag)
    data.get("extra")
    engine = Reader()
    def nested(engine):
        engine.write()
    engine.missing()
"""
    expected = ["Reader.missing"]
    for text in (src, src + "# comment\n" * 3000):
        result = check_python_contracts(tmp_path, {"example.py": text})
        assert [x["symbol"] for x in result["diagnostics"]] == expected


def test_review_history_is_bounded_and_never_contains_code(app):
    root, mcp = app
    secret = "fixture-not-for-telemetry"
    (root / "pkg/core.py").write_text("# " + secret)
    for _ in range(36):
        cycle(app, hypothesis=secret)
    report = cycle(app, "review")
    assert len(mcp._cycle_contexts) == 32
    assert len(mcp._operation_samples) <= 96
    assert secret not in str(report)


def test_review_uses_both_middle_values_and_rejects_invalid_options(app):
    _, mcp = app
    for elapsed in [9, 3, 1, 5]:
        mcp._operation_samples.append(dict(tool="fixture", ok=True, cache_hit=False,
                                           peak_before=0, peak_after=0, ms=elapsed))
    proposal = cycle(app, "review")["proposals"][0]
    assert proposal["median_ms"] == 4 and proposal["p95_ms"] == 9
    assert cycle(app, test_limit="bad")["error"] == "invalid_test_limit_or_timeout"
    assert not cycle(app, timeout_s=float("inf"))["ok"]


def test_xray_reads_and_status_do_not_open_cuda_but_mount_does(app, monkeypatch):
    from chimera_tp.platform import vram_live_twin as live

    root, mcp = app
    attempts = []

    class Offline:
        def index_repo(self, *args, **kwargs):
            return {"ok": False}

        def status(self):
            return {"ok": False, "device": "fake"}

    def open_driver():
        attempts.append("init")
        return Offline()

    monkeypatch.setattr(live, "get_vram_agent_index", open_driver)
    twin = live.VramLiveTwin()
    monkeypatch.setattr(live, "_GLOBAL_LIVE_TWIN", twin)
    assert twin.status()["vram"]["state"] == "not_initialized"
    response = mcp.call_tool("chimera_xray_batch", dict(repo=str(root), ops=[
        dict(op="file_slice", path="pkg/api.py", start_line=1, end_line=2),
        dict(op="list_files", path="."),
        dict(op="regex_search", pattern="compute"),
    ]))
    assert all(r["ok"] for r in response["results"])
    assert not attempts
    assert twin.mount(root, start_watcher=False)["ok"]
    assert twin.status()["vram"]["device"] == "fake"
    assert attempts == ["init"]
    assert "def calc" in twin.read_file_text("pkg/core.py")
    twin.close()


def test_private_bytecode_prefix_prevents_same_metadata_stale_python_import(app):
    import py_compile
    root, mcp = app
    source = root / "pkg/core.py"
    before = source.stat()
    py_compile.compile(str(source), doraise=True)
    source.write_text("def calc(x):\n    return x+1\n")
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    result = mcp.call_tool("chimera_commit_verify", dict(
        repo=str(root), changed_files=["pkg/core.py"], offload="local", auto_harvest=False))
    assert result["ok"], result
    assert not list(root.glob(".chimera-pyc-*"))
