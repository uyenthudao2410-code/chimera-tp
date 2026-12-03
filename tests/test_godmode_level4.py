"""Automated verification suite for CHIMERA-GODMODE v32 (Level-4 Capabilities 1..5)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from chimera_tp.omega_spine.godmode import (
    CausalTimeMachine,
    HgtVaccineFactory,
    NativeRustTransmuter,
    QuantumMultiverseTournament,
    StigmergicTelepathyEngine,
    _find_rustc,
)
from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
from chimera_tp.omega_spine.iron_cage import IronCage


def test_1_hgt_vaccine_extracts_gene_and_sweeps_multi_repo(tmp_path: Path) -> None:
    factory = HgtVaccineFactory(store_path=tmp_path / "vaccines.json")
    reg = factory.register_vaccine_from_fix(
        vaccine_id="autocad_tx_commit_guard",
        title="Ensure Transaction.Commit() before Dispose",
        ext=".cs",
        old_code="using var tr = db.TransactionManager.StartTransaction(); tr.Dispose();",
        new_code="using var tr = db.TransactionManager.StartTransaction(); tr.Commit();",
    )
    assert reg["ok"] is True

    dev = tmp_path / "DEV"
    (dev / "STA_ProjectA").mkdir(parents=True)
    (dev / "STA_ProjectB").mkdir(parents=True)
    (dev / "STA_ProjectA" / "db.py").write_text("import sqlite3\nc = sqlite3.connect('app.db')\n", encoding="utf-8")
    (dev / "STA_ProjectB" / "cad.cs").write_text(
        "class C { void M() { using var tr = db.TransactionManager.StartTransaction(); tr.Dispose(); } }\n",
        encoding="utf-8",
    )

    sweep = factory.sweep_ecosystem(dev)
    assert sweep["ok"] is True
    assert sweep["repos_scanned"] == 2
    ids = {f["vaccine_id"] for f in sweep["findings"]}
    assert "sqlite_missing_busy_timeout" in ids
    assert "autocad_tx_commit_guard" in ids


def test_2_quantum_multiverse_tournament_races_and_promotes_fastest_winner(tmp_path: Path) -> None:
    repo = tmp_path / "race_repo"
    repo.mkdir()
    (repo / "algo.py").write_text("import time\ndef compute(n: int) -> int:\n    return 0\n", encoding="utf-8")
    (repo / "bench.py").write_text(
        "from algo import compute\nassert compute(100) == 4950\n",
        encoding="utf-8",
    )

    cage = IronCage()
    try:
        mv = QuantumMultiverseTournament(cage)
        res = mv.run_multiverse(
            repo,
            variants=[
                {
                    "name": "slow_valid",
                    "edits": [{
                        "path": "algo.py",
                        "content": "import time\ndef compute(n: int) -> int:\n    time.sleep(0.28)\n    return sum(range(n))\n",
                    }],
                },
                {
                    "name": "fast_gauss",
                    "edits": [{
                        "path": "algo.py",
                        "content": "def compute(n: int) -> int:\n    return (n * (n - 1)) // 2\n",
                    }],
                },
                {
                    "name": "broken_buggy",
                    "edits": [{
                        "path": "algo.py",
                        "content": "def compute(n: int) -> int:\n    return -1\n",
                    }],
                },
            ],
            verify_cmd=[sys.executable, "bench.py"],
            promote_winner=True,
        )
        assert res["ok"] is True
        assert res["universes_raced"] == 3
        assert res["winner"] == "fast_gauss"
        assert res["promoted"] is True
        assert "(n * (n - 1)) // 2" in (repo / "algo.py").read_text(encoding="utf-8")
    finally:
        cage.close()


@pytest.mark.skipif(_find_rustc() is None, reason="Requires rustc compiler")
def test_3_native_rust_transmuter_compiles_and_passes_1000_differential_fuzz() -> None:
    py_code = """
    def cad_grid_cost(iters: int, seed: int) -> int:
        acc = seed & 0x7FFFFFFF
        for i in range(iters):
            dx = (acc ^ (i * 2654435761)) & 0xFFFF
            dy = ((acc >> 5) + i * 40503) & 0xFFFF
            acc = (acc + dx + dy) & 0x7FFFFFFF
        return acc
    """
    nt = NativeRustTransmuter()
    res = nt.transmute_and_verify(py_code, "cad_grid_cost", fuzz_rounds=1000, bench_loops=300, max_loop_arg=1500)
    assert res["ok"] is True
    assert res["fuzz_rounds_passed"] == 1000
    assert res["speedup_x"] > 5.0

    # Also prove Differential Fuzz Gate rejects unbounded Python BigInt overflow before right-shift!
    unbounded_py = """
    def bigint_divergent(iters: int, seed: int) -> int:
        h = seed + 1000000
        for i in range(iters + 20):
            h = h * 16777619
        return h >> 13
    """
    rejected = nt.transmute_and_verify(unbounded_py, "bigint_divergent", fuzz_rounds=50)
    assert rejected["ok"] is False
    assert rejected["stage"] == "differential_fuzz_gate"


def test_4_causal_time_machine_selective_agent_rollback_and_auto_bisect(tmp_path: Path) -> None:
    repo = tmp_path / "swarm_repo"
    repo.mkdir()
    (repo / "service.py").write_text(
        "def alpha() -> int:\n    return 1\n\ndef beta() -> int:\n    return 2\n",
        encoding="utf-8",
    )

    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True)
    try:
        # Agent A breaks alpha(), then Agent B adds valuable feature to beta() in the SAME file!
        p1 = rt.mcp._tool_atomic_patch({
            "repo": str(repo),
            "agent_id": "agent-A",
            "edits": [{"path": "service.py", "old": "def alpha() -> int:\n    return 1", "new": "def alpha() -> int:\n    return -999"}],
        })
        assert p1["ok"] is True

        p2 = rt.mcp._tool_atomic_patch({
            "repo": str(repo),
            "agent_id": "agent-B",
            "edits": [{"path": "service.py", "old": "def beta() -> int:\n    return 2", "new": "def beta() -> int:\n    return 200"}],
        })
        assert p2["ok"] is True

        # Auto-Bisect identifies seq=1 (agent-A) as the exact regression culprit!
        bisect = rt.mcp._tool_hive_cortex({
            "repo": str(repo),
            "action": "time_machine",
            "subaction": "auto_bisect",
            "verify_cmd": [sys.executable, "-c", "import service; assert service.alpha() == 1"],
        })
        assert bisect["ok"] is True
        assert bisect["culprit_agent_id"] == "agent-A"
        assert bisect["culprit_seq"] == p1["causal_seq"]

        # Selective rollback of ONLY agent-A restores alpha()==1 while keeping Agent B's beta()==200!
        rb = rt.mcp._tool_hive_cortex({
            "repo": str(repo),
            "action": "time_machine",
            "subaction": "rollback_agent",
            "target_agent_id": "agent-A",
        })
        assert rb["ok"] is True
        final_txt = (repo / "service.py").read_text(encoding="utf-8")
        assert "return 1" in final_txt
        assert "return 200" in final_txt
    finally:
        rt.close()


def test_5_stigmergic_telepathy_injects_turn1_focus_on_terse_prompt(tmp_path: Path) -> None:
    (tmp_path / "PipeRouter.py").write_text(
        "def route_sprinkler_branch(flow_lpm: float) -> float:\n    return flow_lpm * 1.15\n",
        encoding="utf-8",
    )
    ste = StigmergicTelepathyEngine()
    assert ste.should_inject("tối ưu chỗ vừa sửa") is True
    focus = ste.build_ambient_focus(tmp_path)
    assert focus["ok"] is True
    assert focus["hit"] is True
    assert "PipeRouter.py" in focus["text"]
    assert "route_sprinkler_branch" in focus["text"]

    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True)
    try:
        rt.sessions.register("cid-tele", tmp_path)
        # Mark genesis already injected so PreInvocation takes warm path
        rt.hooks._mark_genesis_injected("cid-tele")
        inv = rt.hooks.handle_event(
            "PreInvocation",
            {
                "conversationId": "cid-tele",
                "workspacePaths": [str(tmp_path)],
                "lastUserInput": "tối ưu chỗ vừa sửa",
            },
        )
        raw_inv = str(inv)
        assert "STIGMERGIC TELEPATHY FOCUS" in raw_inv
        assert "PipeRouter.py" in raw_inv
    finally:
        rt.close()
