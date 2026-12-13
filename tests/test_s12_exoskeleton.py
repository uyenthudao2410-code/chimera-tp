"""Comprehensive verification tests for CHIMERA S12: Single-Machine Universal Agent Exoskeleton."""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_s12_pytest_zygote_and_transitive_blake2s_proof_cache(tmp_path: Path) -> None:
    from chimera_tp.platform.speculative_zygote import WindowsPytestZygote

    (tmp_path / "m_math.py").write_text("def double(x):\n    return x * 2\n", encoding="utf-8")
    (tmp_path / "test_m_math.py").write_text("import m_math\ndef test_d():\n    assert m_math.double(21) == 42\n", encoding="utf-8")

    zyg = WindowsPytestZygote()
    try:
        r1 = zyg.run_tests(tmp_path, ["test_m_math.py"], edited_files=["m_math.py"], use_proof_cache=True)
        assert r1["ok"] is True and r1["proof_cache_hit"] is False

        # Immediate repeat without edits -> Transitive BLAKE2s Proof Cache hit (< 5 ms!)
        r2 = zyg.run_tests(tmp_path, ["test_m_math.py"], edited_files=["m_math.py"], use_proof_cache=True)
        assert r2["ok"] is True and r2["proof_cache_hit"] is True and r2["elapsed_ms"] < 50.0

        # Mutate m_math.py to break test -> proof cache MUST invalidate & pseudo-fork evicts old module!
        (tmp_path / "m_math.py").write_text("def double(x):\n    return x * 3\n", encoding="utf-8")
        r3 = zyg.run_tests(tmp_path, ["test_m_math.py"], edited_files=["m_math.py"], use_proof_cache=True)
        assert r3["ok"] is False and r3["proof_cache_hit"] is False
        assert r3["scalpel"] is not None and "CHIMERA TRACEBACK-SCALPEL" in r3["scalpel"]["text"]
    finally:
        zyg.close()


def test_s12_time_travel_cow_snapshot_and_rollback(tmp_path: Path) -> None:
    from chimera_tp.platform.time_travel_cow import TimeTravelShadowWorkspace

    f1 = tmp_path / "a.py"
    f2 = tmp_path / "b.py"
    f1.write_text("VALUE = 1\n", encoding="utf-8")
    f2.write_text("NAME = 'orig'\n", encoding="utf-8")

    tm = TimeTravelShadowWorkspace(root_dir=tmp_path / ".tm_store")
    snap = tm.snapshot(tmp_path, ["a.py", "b.py", "new_file.py"], label="unit")
    assert snap["ok"] is True
    sid = snap["snapshot_id"]

    # Corrupt all 3 files
    f1.write_text("VALUE = 999\n", encoding="utf-8")
    f2.write_text("BROKEN((\n", encoding="utf-8")
    (tmp_path / "new_file.py").write_text("junk\n", encoding="utf-8")

    df = tm.diff(sid)
    assert set(df["changed"]) == {"a.py", "b.py", "new_file.py"}

    rb = tm.rollback(sid)
    assert rb["ok"] is True
    assert f1.read_text(encoding="utf-8") == "VALUE = 1\n"
    assert f2.read_text(encoding="utf-8") == "NAME = 'orig'\n"
    assert not (tmp_path / "new_file.py").exists()


def test_s12_traceback_scalpel_and_one_turn_hyper_verbs(tmp_path: Path) -> None:
    from chimera_tp.omega_spine.hyper_verbs import edit_and_prove, scalpel_traceback

    # 1. Traceback Scalpel cuts site-packages/_pytest noise by >= 60%
    noisy_tb = (
        "Traceback (most recent call last):\n"
        + '  File "C:\\Python311\\Lib\\site-packages\\_pytest\\runner.py", line 341, in from_call\n    result = func()\n' * 15
        + '  File "C:\\Python311\\Lib\\site-packages\\pluggy\\_callers.py", line 103, in _multicall\n    res = hook_impl.function(*args)\n' * 10
        + '  File "my_repo/core.py", line 42, in compute\n    assert val == 10\n'
        + "E   AssertionError: assert 9 == 10\n"
        + "FAILED tests/test_core.py::test_compute - AssertionError\n"
    )
    sc = scalpel_traceback(noisy_tb)
    assert sc["ok"] is True and sc["reduction_pct"] >= 70.0
    assert "my_repo/core.py" in sc["text"] and "AssertionError" in sc["text"]
    assert "_pytest" not in sc["text"]

    # 2. Hyper-Verb `edit_and_prove`: auto-heals missing `import json` and proves GREEN in 1 call!
    (tmp_path / "mod_hp.py").write_text("def fmt(d):\n    return str(d)\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_mod_hp.py").write_text(
        "import mod_hp\ndef test_fmt():\n    assert mod_hp.fmt({'a': 1}) == '{\"a\": 1}'\n",
        encoding="utf-8",
    )
    # Deliberately introduce json.dumps WITHOUT `import json` -> edit_and_prove's Micro-Doctor auto-heals & passes!
    ep = edit_and_prove(
        tmp_path,
        [{"path": "mod_hp.py", "old": "return str(d)", "new": "return json.dumps(d)"}],
        tests=["tests/test_mod_hp.py"],
        auto_heal=True,
    )
    assert ep["ok"] is True and ep["auto_healed"] is True and ep["tests_ok"] is True

    # Deliberately introduce failing logic -> edit_and_prove MUST auto-rollback cleanly!
    ep_bad = edit_and_prove(
        tmp_path,
        [{"path": "mod_hp.py", "old": "return json.dumps(d)", "new": "return 'wrong'"}],
        tests=["tests/test_mod_hp.py"],
        auto_heal=False,
        rollback_on_fail=True,
    )
    assert ep_bad["ok"] is False and ep_bad["rolled_back"] is True
    assert "json.dumps(d)" in (tmp_path / "mod_hp.py").read_text(encoding="utf-8")


def test_s12_named_pipe_ipc_ptx_grep_and_screensaver_darwin(tmp_path: Path) -> None:
    from chimera_tp.platform.ptx_vram_grep import PtxVramGrepEngine
    from chimera_tp.platform.screensaver_darwin import ScreensaverDarwinEngine

    # 1. Win32 Named-Pipe IPC round-trip (< 5 ms!)
    if sys.platform == "win32":
        from chimera_tp.platform.win_named_pipe_ipc import Win32NamedPipeServer, call_named_pipe_json

        pipe = r"\\.\pipe\chimera_spine_test_s12"
        srv = Win32NamedPipeServer(lambda req: {"ok": True, "echo": req.get("msg")}, pipe_name=pipe)
        assert srv.start() is True
        try:
            r = call_named_pipe_json({"msg": "zero_tcp_fast"}, pipe_name=pipe)
            assert r["ok"] is True and r["echo"] == "zero_tcp_fast" and r["ipc_roundtrip_ms"] < 25.0
        finally:
            srv.stop()

    # 2. CUDA PTX sm_30/sm_75 (or CPU fallback) exact byte needle scan
    eng = PtxVramGrepEngine()
    try:
        hay = (b"alpha beta gamma delta\n" * 4000) + b"CHIMERA_PTX_NEEDLE_777" + (b"padding line\n" * 4000)
        res = eng.scan_bytes(hay, b"CHIMERA_PTX_NEEDLE_777")
        assert res["ok"] is True and len(res["hits"]) == 1
        off = res["hits"][0]
        assert hay[off : off + len(b"CHIMERA_PTX_NEEDLE_777")] == b"CHIMERA_PTX_NEEDLE_777"
    finally:
        eng.close()

    # 3. Screensaver Darwin choreography + forced idle transcript audit
    fake_brain = tmp_path / "brain"
    lg = fake_brain / "conv1" / ".system_generated" / "logs"
    lg.mkdir(parents=True)
    (lg / "transcript.jsonl").write_text("read substrate.py\nread substrate.py\nNameError: bad\n", encoding="utf-8")
    dar = ScreensaverDarwinEngine(brain_root=fake_brain, out_path=tmp_path / "darwin.json")
    aud = dar.run_idle_audit(force=True)
    assert aud["ok"] is True and aud["ran"] is True and aud["transcripts_scanned"] == 1
    assert aud["top_hot_files"][0]["file"] == "substrate.py"


def test_s12_mcp_6tool_invariant_and_http_e2e(tmp_path: Path) -> None:
    from chimera_tp.dashboard import ChimeraDaemon, OpsConfig
    from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

    aka = AkashicCortex(db_path=tmp_path / "aka.sqlite")
    try:
        mcp = StreamableMcpServer(cortex=aka)
        code, tools_res, _ = mcp.handle_post(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode())
        assert code == 200 and len(tools_res["result"]["tools"]) == 6
        st = mcp.call_tool("chimera_hive_cortex", {"action": "exoskeleton_status"})
        assert st["ok"] is True and st["schema"] == "chimera.exoskeleton.v1"
    finally:
        aka.close()

    cfg = OpsConfig(
        role="server", node_name="s12-e2e", dashboard_bind="127.0.0.1:0",
        beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0,
        warp_port=-1, edge_proxy_port=-1,
        allowed_query_roots=[str(tmp_path)], search_roots=[str(tmp_path)],
        edge_targets={}, phantom_enabled=False,
    )
    d = ChimeraDaemon(config=cfg, ops_dir=tmp_path / "ops", auto_seed_on_empty=False).start()
    try:
        base = f"http://127.0.0.1:{d.http_addr[1]}"
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        ex_st = json.loads(op.open(f"{base}/v1/exoskeleton/status", timeout=5).read())
        assert ex_st["ok"] is True and "time_travel" in ex_st and "screensaver_darwin" in ex_st

        deck = json.loads(op.open(f"{base}/v1/autopoiesis/deck", timeout=5).read())
        assert deck["ok"] is True and "exoskeleton" in deck and "choreography_phase" in deck["exoskeleton"]
    finally:
        d.close()
