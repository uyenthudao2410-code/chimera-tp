"""Checks for the opt-in context experiments through the six-tool MCP catalog."""
from __future__ import annotations

import json
import sys

import pytest

from chimera_tp.omega_spine import agent_cycle, context_harness
from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
from chimera_tp.platform import peer_guard


FILES = ["pkg/core.py", "pkg/a.py", "pkg/b.py", "pkg/c.py"]
TEST = "tests/test_api.py"
VIA = "pkg/api.py"
INTENT = "refine_context"


def workspace(root):
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pkg/__init__.py").touch()
    for name in FILES:
        (root / name).write_text("def calc(n): return n+1\n")
    (root / VIA).write_text("from .core import calc\n")
    (root / TEST).write_text("from pkg.api import calc\ndef test_calc(): assert calc(2)==3\n")
    return root


@pytest.fixture(autouse=True)
def local_ring(tmp_path, monkeypatch):
    ring = tmp_path / "nixl.bin"
    monkeypatch.setenv("CHIMERA_NIXL_RING", str(ring))
    return ring


@pytest.fixture
def app(tmp_path):
    root = workspace(tmp_path / "project")
    runtime = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True, enable_dotnet_build=False)
    try:
        yield root, runtime.mcp
    finally:
        runtime.close()


def cycle(app, **options):
    root, server = app
    args = dict(repo=str(root), action="agent_cycle", goal="inspect",
                changed_files=FILES, intent=INTENT, conversation_id="context-lab")
    args.update(options)
    return server.call_tool("chimera_hive_cortex", args)


def report(response):
    return response["evidence"]["context_harness"]


def files(response):
    return [item["path"] for item in response["context"]]


def test_one_read_batch_and_same_obligations(app, monkeypatch):
    batches = []
    real = agent_cycle.context_batch

    def count(repo, reads, hashes):
        batches.append([row["path"] for row in reads])
        return real(repo, reads, hashes)

    monkeypatch.setattr(agent_cycle, "context_batch", count)
    plain = cycle(app, intent="")
    one = cycle(app, rounds=1)
    two = cycle(app)
    assert "context_harness" not in plain["evidence"]
    assert files(plain) == files(one) == FILES
    assert report(one)["reason"] == "no_gain"
    assert report(one)["selected"] == "baseline" and report(one)["composed"] == 0
    assert report(one)["input_sha256"] == report(two)["input_sha256"]
    assert files(two) == [FILES[0], VIA, TEST, FILES[1]]
    assert batches == [FILES, FILES, files(two)]
    assert plain["plan"]["tests"] == two["plan"]["tests"] == [TEST]
    assert report(two)["probes"] == {"pairs": 0, "paths": 1}
    assert report(two)["baseline"] == 0 and report(two)["selected"] == "paths"
    assert report(two)["composed"] == 1
    assert report(two)["delivered"] and not report(two)["learned"]
    assert not report(two)["promoted"] and not two["evidence"]["task_verified"]
    continued = cycle(app, previous=two["context_id"])
    assert files(continued) == FILES[2:]
    assert report(continued)["reason"] == "no_gap"
    assert continued["unchanged_skipped"] == 4
    # Repeated content with one changed file must not be considered fully seen.
    (app[0] / VIA).write_text("from .core import calc  # new\n")
    assert files(cycle(app, previous=continued["context_id"])) == [VIA]


def test_probe_budget_is_strict_and_opt_in(app):
    for value in (True, 0, 3, "2", 1.0, -1):
        assert cycle(app, rounds=value)["error"] == "expected_1_or_2_context_probes"
    assert files(cycle(app, intent="other", rounds=55)) == FILES
    lost = cycle(app, previous="absent")
    assert report(lost)["reason"] == "uncertain_scope"
    assert files(lost) == FILES


def test_reuse_requires_distinct_input_and_same_scope(app, tmp_path, monkeypatch):
    root, server = app
    first = cycle(app, goal="verify", force=True, hypothesis="private-marker")
    if sys.platform.startswith("linux") and not peer_guard.in_verified_slot():
        assert first["error"] == "guarded_build_required"
        return
    assert first["ok"] and report(first)["learned"], first
    hint = server._cycle_contexts[first["context_id"]]["lesson"]
    assert hint["proof_sha256"] == first["verify"]["receipt"]["sha256"]
    assert all(key not in json.dumps(hint) for key in ("private-marker", "core.py", "calc"))
    assert report(cycle(app, rounds=1))["suggested_by"] is None
    cached = cycle(app, goal="verify")
    assert cached["verify"]["cache_hit"] and not report(cached)["learned"]

    # A fresh request (no previous token) must use its own graph and context.
    (root / FILES[0]).write_text("def calc(n): return 1+n\n")
    other = workspace(tmp_path / "other")
    (other / FILES[0]).write_text("def calc(n): return 1+n\n")
    for fields in (dict(repo=str(other)), dict(conversation_id="elsewhere"),
                   dict(conversation_id=""), dict(conversation_id="   ")):
        assert report(cycle(app, rounds=1, **fields))["suggested_by"] is None
    with monkeypatch.context() as env:
        env.setenv("CHIMERA_CONTEXT_TEST", "modified")
        assert report(cycle(app, rounds=1))["suggested_by"] is None
    warm = cycle(app, rounds=1)
    assert not warm["resumed"] and warm["files_read"] == 4
    assert report(warm)["suggested_by"] == report(first)["input_sha256"]
    assert report(warm)["input_sha256"] != report(warm)["suggested_by"]
    assert report(warm)["probes"] == {"paths": 1} and TEST in files(warm)
    assert not report(warm)["learned"]
    server._cycle_contexts[first["context_id"]]["at"] -= 1801
    assert report(cycle(app, rounds=1))["suggested_by"] is None


def test_red_test_stays_red_and_cannot_teach(app):
    root, server = app
    (root / FILES[0]).write_text("def calc(n): return n-1\n")
    red = cycle(app, goal="verify")
    if sys.platform.startswith("linux") and not peer_guard.in_verified_slot():
        assert red["error"] == "guarded_build_required"
        return
    assert not red["ok"] and red["verify"]["exit_code"] == 1
    assert report(red)["selected"] == "paths" and not report(red)["learned"]
    assert server._cycle_contexts[red["context_id"]]["lesson"] is None
    assert red["evidence"]["outstanding_tests"] == [TEST]
    (root / TEST).rename(root / "tests/removed.py")
    retry = cycle(app, goal="verify", previous=red["context_id"])
    assert retry["error"] == "prior_tests_not_verified"
    assert not report(retry)["learned"] and not retry["evidence"]["task_verified"]


def test_context_race_invalidates_proposal(app, monkeypatch):
    real = agent_cycle.context_batch

    def change(repo, reads, hashes):
        (repo / VIA).write_text("changed = True\n")
        return real(repo, reads, hashes)

    monkeypatch.setattr(agent_cycle, "context_batch", change)
    result = cycle(app)
    assert result["error"] == "inputs_changed" and not result["ok"]
    assert not report(result)["delivered"] and not report(result)["learned"]
    assert files(cycle(app, previous=result["context_id"])) == FILES


def test_partial_graph_guides_only_inspection(app):
    (app[0] / "tests/test_other.py").write_text("from pkg.api import calc\n")
    partial = cycle(app, test_limit=1)
    assert "test_limit" in partial["plan"]["warnings"]
    assert report(partial)["partial"] and not report(partial)["learned"]
    assert report(partial)["selected"] == "paths"
    if sys.platform.startswith("linux") and not peer_guard.in_verified_slot():
        return
    blocked = cycle(app, goal="verify", test_limit=1)
    assert blocked["error"] == "incomplete_selection" and blocked["verify"] is None
    assert files(blocked) == FILES and report(blocked)["reason"] == "uncertain_scope"


def choose(paths, *, failed=(), warnings=(), prior=(), changed=FILES, budget=2):
    tests = [path[-1] for path in paths]
    evidence = [dict(reason="imports", test=p[-1], path=p, hops=len(p)-1,
                     previously_failed=p[-1] in failed) for p in paths]
    plan = dict(scope="static_python", tests=tests, evidence=evidence, warnings=warnings)
    hashes = {name: "abc" for name in [*changed, *(x for p in paths for x in p)]}
    return context_harness.select(plan, changed, hashes, set(), changed[:4], budget=budget,
                                  lessons=prior, inspect=True)


def test_direct_dependencies_deduplicate_probes_and_keep_complete_paths():
    direct = [[FILES[0], TEST], [FILES[1], "other.py"]]
    choice = choose(direct)
    assert choice.report["probes"] == {"pairs": 2}
    assert choice.files == [FILES[0], TEST, FILES[1], "other.py"]
    paths = [[FILES[0], TEST], [FILES[0], "new.py"], [FILES[0], VIA, "red.py"]]
    protected = choose(paths, changed=[FILES[0], TEST, "red.py", FILES[1]], failed=("red.py",))
    assert protected.files[:3] == [FILES[0], TEST, "red.py"]
    assert protected.report["baseline"] == 1 and protected.report["composed"] == 2


def test_composition_restores_unjustified_displacements():
    # The pairs proposal brings in a useful test and an unrelated endpoint
    # whose long chain cannot fit. Give the latter slot back to the caller.
    paths = [[FILES[0], TEST], [FILES[0], "m1", "m2", "m3", "unconnected.py"]]
    selected = choose(paths, budget=1)
    assert selected.report["probes"] == {"pairs": 1}
    assert selected.files == [FILES[0], TEST, FILES[1], FILES[2]]
    assert selected.report["composed"] == 1
    tied = choose(paths, budget=2)
    assert tied.report["probes"] == {"pairs": 1, "paths": 1}
    assert tied.report["selected"] == "pairs" and tied.files == selected.files


def test_unreusable_receipt_or_anonymous_session_cannot_teach(app, monkeypatch):
    if sys.platform.startswith("linux") and not peer_guard.in_verified_slot():
        pytest.skip("requires guarded execution")
    root, server = app

    def verify(request, *, context_hashes):
        reads = agent_cycle.context_batch(root, request["reads"], context_hashes)
        # Mutate the fields independently. One favourable flag alone cannot
        # authorize learning from an inconsistent or incomplete receipt.
        cid = request["conversation_id"]
        receipt = dict(sha256="a" * 64, reusable=cid not in {"unusable", "external"},
                       reason="external_toolchain" if cid in {"external", "uncertain"} else "stable")
        return dict(ok=True, phases_executed=["reads", "verify"], reads=reads,
                    verify=dict(runner="pytest", ok=True, exit_code=0, cache_hit=False, receipt=receipt))

    monkeypatch.setattr(server, "_execute_turn_transaction", verify)
    for cid in ("unusable", "external", "uncertain", "", "   "):
        result = cycle(app, goal="verify", conversation_id=cid)
        assert result["ok"] and report(result)["selected"] == "paths"
        assert not report(result)["learned"]
        assert server._cycle_contexts[result["context_id"]]["lesson"] is None


def test_shared_bridge_beats_the_first_fitting_path():
    paths = [[FILES[1], "first.py"], [FILES[0], VIA, TEST], [FILES[0], VIA, "other.py"]]
    choice = choose(paths)
    assert choice.report["routing"] == "unavailable"
    assert choice.report["probes"] == {"pairs": 0, "paths": 2}
    assert choice.files == [FILES[0], VIA, TEST, "other.py"]
    assert 0 < choice.report["search_states"] <= 255
    # A previously red test in the greedy proposal cannot be traded away.
    protected = choose(paths, failed=["first.py"])
    assert "first.py" in protected.files
    assert protected.report["composed"] == 1


def test_small_graphs_against_exhaustive_four_file_oracle():
    from itertools import combinations

    pool = [
        [FILES[0], "t1"], [FILES[1], "t2"], [FILES[2], "t3"],
        [FILES[0], VIA, "t4"], [FILES[0], VIA, "t5"], [FILES[1], VIA, "t6"],
    ]
    for size in range(1, len(pool) + 1):
        for graph in combinations(pool, size):
            choice = choose(graph)
            names = set(FILES).union(*graph) - {FILES[0]}
            optimal = max(sum(set(path) <= {FILES[0], *group} for path in graph)
                          for group in combinations(names, 3))
            assert len(set(choice.files)) == 4 and choice.files[0] == FILES[0]
            assert choice.report["composed"] == optimal, graph
            assert sum(set(p) <= set(choice.files) for p in graph) == optimal


def test_search_is_bounded_and_does_not_recount_duplicate_evidence():
    paths = [[FILES[0], f"tests/test_{i}.py"] for i in range(24)]
    choice = choose(paths + paths)
    assert choice.report["search_states"] == 255
    assert choice.files == [FILES[0], *(path[-1] for path in paths[:3])]
    assert choice.report["composed"] == 3
    large = choose(paths + [[FILES[0], "another.py"]])
    assert large.files == choice.files and large.report["search_states"] == 0


def test_endo_can_only_reduce_work_and_never_teach_under_pressure(app, local_ring):
    from chimera_tp.platform.bios.endocrine import ENDO_OFFSET, pack_endocrine_block

    block = pack_endocrine_block({"adrenaline": 1.0, "cortisol": 1.0})
    local_ring.write_bytes(bytes(ENDO_OFFSET) + block)
    busy = cycle(app, rounds=2, pressure=False, experiment=True)
    assert report(busy)["routing"] == "pressure"
    assert report(busy)["probes"] == {"paths": 1}
    assert report(busy)["search_states"] == 0
    assert busy["files_read"] == 4 and busy["plan"]["tests"] == [TEST]
    selection = choose([[FILES[0], VIA, TEST]])
    _, hint = selection.observe(busy["context"], stable=True, proof_sha256="c" * 64)
    assert hint is None
    local_ring.write_bytes(bytes(ENDO_OFFSET) + block[:-1] + bytes([block[-1] ^ 1]))
    fallback = cycle(app, rounds=2, ring_path="ignored")
    assert report(fallback)["routing"] == "unavailable"
    assert report(fallback)["probes"] == {"pairs": 0, "paths": 1}
    assert files(fallback) == files(busy)
    assert fallback["plan"]["tests"] == busy["plan"]["tests"]


def test_malformed_digest_cannot_teach():
    result = choose([[FILES[0], VIA, TEST]])
    snippets = [{"path": name} for name in result.files]
    for bad in (True, "z" * 64, "f" * 63, "f" * 65, "f" * 64 + "\n"):
        assert result.observe(snippets, stable=True, proof_sha256=bad)[1] is None


def test_bad_hint_is_retested_and_loses_to_baseline():
    original = choose([[FILES[0], VIA, TEST]])
    result, lesson = original.observe([{"path": name} for name in original.files],
                                      stable=True, proof_sha256="a" * 64)
    assert result["learned"]
    too_long = [[FILES[0], "one", "two", "three", TEST]]
    challenger = choose(too_long, prior=[lesson], budget=1)
    assert challenger.report["suggested_by"] == lesson["input_sha256"]
    assert challenger.report["probes"] == {"paths": 0}
    assert challenger.files == FILES
    assert choose(too_long, prior=[lesson], warnings=["graph_limit"]).report["suggested_by"] is None
    assert choose(too_long, prior=[lesson], warnings=["unstable_read"]).report["probes"] == {}
    assert choose(too_long, prior=[lesson], failed=[TEST]).report["suggested_by"] is None
    assert original.observe([], stable=True, proof_sha256="b" * 64)[1] is None


def test_truncated_paths_missing_files_and_heuristic_matches_never_count():
    row = dict(reason="imports", test=TEST, path=[FILES[0], VIA, TEST],
               previously_failed=False, hops=2)
    hashes = dict.fromkeys([*FILES, TEST, VIA], "abc")
    for edits in (dict(hops=9), dict(reason="filename"), dict(reason="fallback"),
                  dict(path=[FILES[0], "missing", TEST]), dict(path=[FILES[0], VIA, VIA])):
        plan = dict(scope="static_python", evidence=[{**row, **edits}], warnings=[], tests=[TEST])
        result = context_harness.select(plan, FILES, hashes, set(), FILES, budget=2)
        assert result.files == FILES and result.report["reason"] == "no_complete_paths"
