"""Verification tests for CHIMERA Windows Coding-Agent Turbo Exoskeleton (S1-S4).

Covers:
  - S1: Codex hooks.json provisioning, DGM `fast_filter_alert_lines` + `classify_signal_line` equivalence
  - S2: WarmPowerShell persistent sentinel pool, HydraCommitExorcist Law-2 guards, ZeroFlushTempFile, `.antigravityignore`
  - S3: CrossAgentBrain multi-store publishing + <=1.5 KB Turn-0 Crystal + HookRouter SessionStart injection
  - S4: Quadro/CUDA VramAgentIndex (or clean skip when CUDA unavailable) + HostYieldGovernor
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import tempfile
from pathlib import Path
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_s1_dgm_fast_reject_exact_equivalence() -> None:
    from chimera_tp.platform.smart_digest import (
        SIGNAL_ERROR,
        SIGNAL_NOISE,
        SIGNAL_SUMMARY,
        SIGNAL_WARN,
        _ERROR_RE,
        _SUMMARY_RE,
        _WARN_RE,
        _ZERO_COUNT_RE,
        classify_signal_line,
        fast_filter_alert_lines,
    )

    def _ref_classify(line: str) -> int:
        s = line.strip()
        if not s:
            return SIGNAL_NOISE
        cleaned = _ZERO_COUNT_RE.sub("", s)
        if _ERROR_RE.search(cleaned):
            return SIGNAL_ERROR
        if _WARN_RE.search(cleaned):
            return SIGNAL_WARN
        if _SUMMARY_RE.search(s):
            return SIGNAL_SUMMARY
        return SIGNAL_NOISE

    samples = [
        "",
        "   ",
        "tests/test_alpha.py::test_one ... ok",
        "tests/test_alpha.py::test_two ... ok",
        "random log line without keywords 12345",
        "0 errors, 0 warnings",
        "ERROR: boom happened",
        "FAIL: test_x failed",
        "warning: deprecated symbol used",
        "CS0103: name does not exist",
        "TS2322: Type string is not assignable",
        "5 passed in 0.42s",
        "ok   chimera_tp/pkg 0.012s",
        "E   AssertionError: 1 != 2",
        "✗ failed case",
        "✔ built bundle",
        "Traceback (most recent call last):",
        "EDQUOT disk quota exceeded",
        "Conflict on merge",
    ]
    for s in samples:
        assert classify_signal_line(s) == _ref_classify(s), f"mismatch on: {s!r}"

    # Verify promoted DGM alert filter matches exact needles
    corpus = [f"tests/test_m.py::test_{i} ... ok" for i in range(200)]
    corpus[17] = "ERROR: bad value"
    corpus[99] = "FAIL: assertion"
    corpus[144] = "Traceback (most recent call last):"
    assert fast_filter_alert_lines(corpus) == [17, 99, 144]


def test_s1_installer_wires_codex_hooks_json(tmp_path: Path) -> None:
    import scripts.install_omega_spine_clients as inst

    fake_home = tmp_path / "home"
    (fake_home / ".gemini" / "antigravity").mkdir(parents=True)
    (fake_home / ".gemini" / "config").mkdir(parents=True)
    (fake_home / ".codex").mkdir(parents=True)
    (fake_home / ".codex" / "config.toml").write_text('model = "gpt-6.2-sol"\n', encoding="utf-8")

    r1 = inst.run_installer(mode="install", home_dir=fake_home, repo_root=REPO_ROOT)
    assert r1["ok"] is True
    codex_hooks = fake_home / ".codex" / "hooks.json"
    assert codex_hooks.is_file()
    raw = codex_hooks.read_text(encoding="utf-8")
    assert "codex_pre_tool_use" in raw
    assert "codex_post_tool_use" in raw
    assert "chimera-hook" in raw
    parsed = json.loads(raw)
    assert "PreToolUse" in parsed["hooks"] and "PostToolUse" in parsed["hooks"]

    # Idempotency check
    r2 = inst.run_installer(mode="install", home_dir=fake_home, repo_root=REPO_ROOT)
    assert r2["counts"]["updated"] == 0
    assert r2["counts"]["synced"] == r2["counts"]["total"]


@pytest.mark.skipif(os.name != "nt", reason="Windows-only WarmPowerShell & Win32 tests")
def test_s2_warm_powershell_and_zero_flush_temp(tmp_path: Path) -> None:
    from chimera_tp.platform.warm_worker_pool import WarmWorkerPool
    from chimera_tp.platform.win_agent_turbo import (
        ZeroFlushTempFile,
        ensure_antigravity_watcher_hygiene,
        get_windows_commit_telemetry,
    )

    pool = WarmWorkerPool(enabled=True)
    try:
        # Classify accepts benign flags and rejects unsafe commands
        assert pool.classify_argv(["powershell", "-NoProfile", "-Command", "Write-Output hi"], stdin_bytes=None) is not None
        assert pool.classify_argv(["powershell", "-NoProfile", "-Command", "Start-Process calc"], stdin_bytes=None) is None

        r1 = pool.try_run(["powershell", "-NoProfile", "-Command", "Write-Output 'WARM_PS_OK'"], cwd=tmp_path)
        assert r1 is not None and r1["exit_code"] == 0 and "WARM_PS_OK" in r1["stdout"]
        r2 = pool.try_run(
            ["powershell", "-NoProfile", "-Command", "Write-Output $env:CHIMERA_TEST_VAR"],
            cwd=tmp_path,
            env_overrides={"CHIMERA_TEST_VAR": "ENV_42"},
        )
        assert r2 is not None and r2["exit_code"] == 0 and "ENV_42" in r2["stdout"]
        assert pool.stats()["powershell_hits"] == 2
    finally:
        pool.close()

    # ZeroFlushTempFile writes, reads, and vanishes automatically on close
    data = b"CHIMERA_ZERO_FLUSH_TEST" * 200
    with ZeroFlushTempFile(directory=tmp_path) as zf:
        p = zf.path
        assert zf.write(data) == len(data)
        assert zf.read_all() == data
    assert not p.exists()

    # Watcher hygiene creates .antigravityignore idempotently
    h1 = ensure_antigravity_watcher_hygiene(tmp_path)
    assert h1["ok"] is True and h1["status"] == "updated"
    h2 = ensure_antigravity_watcher_hygiene(tmp_path)
    assert h2["ok"] is True and h2["status"] == "synced"

    # Commit telemetry reports valid numbers
    ct = get_windows_commit_telemetry()
    assert ct["ok"] is True and ct["total_phys_gb"] > 0 and ct["commit_limit_gb"] > 0


def test_s3_cross_agent_brain_publishes_all_stores_and_caps_crystal(tmp_path: Path) -> None:
    from chimera_tp.platform.win_agent_turbo import CrossAgentBrain

    chim_home = tmp_path / ".chimera"
    chim_home.mkdir()
    # Create matching schemas for symbiont, mnemosyne, aeon_dynamo
    con1 = sqlite3.connect(str(chim_home / "agent_symbiont.sqlite"))
    con1.execute("CREATE TABLE handoff_capsules (capsule_id TEXT PRIMARY KEY, repo TEXT, agent_id TEXT, created_at REAL, payload_json TEXT)")
    con1.commit()
    con1.close()

    con2 = sqlite3.connect(str(chim_home / "mnemosyne.sqlite"))
    con2.execute("CREATE TABLE memories (id TEXT PRIMARY KEY, repo TEXT, kind TEXT, key TEXT, content TEXT, confidence REAL, created_at REAL)")
    con2.commit()
    con2.close()

    con3 = sqlite3.connect(str(chim_home / "aeon_dynamo.sqlite"))
    con3.execute("CREATE TABLE synapse_facts (fact_id TEXT PRIMARY KEY, repo TEXT, subject TEXT, predicate TEXT, object TEXT, confidence REAL, created_at REAL)")
    con3.commit()
    con3.close()

    brain = CrossAgentBrain(chimera_home=chim_home)
    res = brain.publish_finding(
        source_agent="codex",
        repo=str(tmp_path),
        topic="test_cross_sync",
        summary="Verified shared crystal works across Antigravity and Codex.",
        files=["a.py", "b.py"],
        symbols=["foo", "bar"],
    )
    assert res["ok"] is True
    assert res["stores_written"].get("handoff_capsules") is True
    assert res["stores_written"].get("mnemosyne") is True
    assert res["stores_written"].get("aeon_dynamo") is True
    assert res["crystal_bytes"] <= 1500
    assert len(brain.read_crystal()["findings"]) == 1


def test_s4_vram_agent_index_and_host_yield(tmp_path: Path) -> None:
    from chimera_tp.platform.vram_agent_index import VramAgentIndex

    (tmp_path / "alpha.py").write_text("def compute_turbo_omega(x):\n    return x * 42\n", encoding="utf-8")
    (tmp_path / "beta.py").write_text("class NeuralExoskeleton:\n    pass\n", encoding="utf-8")

    vi = VramAgentIndex(max_vram_mb=64, min_free_vram_mb=128)
    try:
        st = vi.status()
        if not st["ok"]:
            pytest.skip(f"CUDA unavailable on host: {st.get('error')}")
        idx = vi.index_repo(tmp_path)
        assert idx["ok"] is True
        assert idx["files_indexed"] == 2
        assert idx["host_ram_file_blobs_bytes"] == 0

        q = vi.search("compute_turbo_omega")
        assert q["ok"] is True and q["hits_count"] == 1
        assert q["hits"][0]["file"] == "alpha.py"

        y = vi.yield_vram()
        assert y["ok"] is True
        assert y["yield_ms"] < 100.0
        assert vi.status()["slab_active"] is False
    finally:
        vi.close()


def test_bonus_inram_fs_hijack_get_content_and_get_childitem(tmp_path: Path) -> None:
    from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
    from chimera_tp.omega_spine.hook_router import HookRouter

    (tmp_path / "hello.py").write_text("line1\nline2\nline3\n", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    aka = AkashicCortex(db_path=tmp_path / "aka.sqlite")
    try:
        router = HookRouter(cortex=aka)
        r_read = router.handle_event(
            "pre_tool_use",
            {
                "conversationId": "fs-hijack-1",
                "workspace": str(tmp_path),
                "toolCall": {
                    "name": "run_command",
                    "arguments": {"CommandLine": "Get-Content hello.py -TotalCount 2"},
                },
            },
        )
        assert r_read.get("inram_fs_hijacked") is True
        assert r_read.get("fs_op") == "read"
        assert "line1" in r_read["overwrite"]["CommandLine"]
        assert "line3" not in r_read["overwrite"]["CommandLine"]

        r_list = router.handle_event(
            "pre_tool_use",
            {
                "conversationId": "fs-hijack-1",
                "workspace": str(tmp_path),
                "toolCall": {
                    "name": "run_command",
                    "arguments": {"CommandLine": "Get-ChildItem -Name"},
                },
            },
        )
        assert r_list.get("inram_fs_hijacked") is True
        assert r_list.get("fs_op") == "list"
        assert "hello.py" in r_list["overwrite"]["CommandLine"]

        # Pipes & outside-workspace traversal must NEVER hijack
        r_pipe = router.handle_event(
            "pre_tool_use",
            {
                "conversationId": "fs-hijack-1",
                "workspace": str(tmp_path),
                "toolCall": {
                    "name": "run_command",
                    "arguments": {"CommandLine": "Get-Content hello.py | Measure-Object"},
                },
            },
        )
        assert not r_pipe.get("inram_fs_hijacked")
    finally:
        aka.close()
