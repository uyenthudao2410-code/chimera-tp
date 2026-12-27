"""Lifecycle, isolation, local CLI and Frontier integration tests for Part XXXIX."""

import hashlib
import json
import math
import os
import subprocess
import sys
from contextlib import closing
from urllib.parse import urlparse

import pytest

from chimera_tp.platform.aeon_dynamo import NixlSignalRing
from chimera_tp.platform.bios.endocrine import EndocrineSystem, HOMEOSTASIS_SETPOINTS
from chimera_tp.platform.bios.stigmergy import StigmergicEpigenome
from chimera_tp.platform.frontier.engine import ChimeraFrontierEngine
from chimera_tp.platform.frontier.ouroboros import cli, status
from chimera_tp.platform.frontier.ouroboros.fleet import Fleet
from chimera_tp.platform.frontier.ouroboros.lastpage import LastPage
from chimera_tp.platform.frontier.ouroboros.policy import SAFE, choose, read_policy, text_windows
from chimera_tp.platform.mnemosyne import AkashicRawStore
from chimera_tp.platform.noosphere_organism import GlobalWorkspaceCortex


def levels(**kwargs):
    return {**HOMEOSTASIS_SETPOINTS, **kwargs}


def test_policy_priorities_and_missing_values():
    assert choose({}) == SAFE
    assert choose(levels(dopamine=math.nan)) == SAFE
    assert choose(levels(), peer_temp_c=math.inf) == SAFE
    assert choose(levels(cortisol=1), pressure=True).passes == 1
    assert choose(levels(adrenaline=1, cytokine=1)).alpha == 1
    assert choose(levels(cortisol=1), peer_temp_c=65).mode == "pressure"
    assert choose(levels(cytokine=1, melatonin=1), idle_s=1800).mode == "surprise"
    assert choose(levels(), surprise=0.95).passes == 15
    assert choose(levels(dopamine=1, oxytocin=0.8)).chunk_tokens == 8192
    assert choose(levels(dopamine=0.9, oxytocin=1)).chunk_tokens == 16384
    assert not choose(levels(melatonin=1), idle_s=899).consolidate
    assert choose(levels(melatonin=1), idle_s=900).consolidate


def test_windows_preserve_long_tail_and_handle_adversarial_newlines():
    text = "".join(f"row{i:06}: " + "x" * 383 + "\n" for i in range(300))
    for plan in (SAFE, choose(levels(cortisol=1)), choose(levels(dopamine=1, oxytocin=1))):
        windows = text_windows(text, plan)
        assert all(len(w.encode()) <= plan.chunk_tokens for w in windows)
        joined = "".join(windows)
        assert "row000299:" in joined
        if plan.keep_previous:
            assert all(f"row{i:06}:" in joined for i in range(300))


def test_endo_and_ring_are_compatible_and_crc_errors_do_not_trigger_replay(tmp_path):
    path = tmp_path / "nixl.bin"
    assert not read_policy(path)["valid"]
    with EndocrineSystem(path, initial_levels={"cytokine": 1}) as endocrine:
        with closing(NixlSignalRing(path)) as ring:
            assert ring.publish("kv_hint", {"id": "a"})["ok"]
            assert read_policy(path)["plan"]["mode"] == "surprise"
            endocrine.secrete("adrenaline", 1)
            assert read_policy(path)["plan"]["mode"] == "pressure"
            assert ring.drain()[0]["payload"] == {"id": "a"}
    with path.open("r+b") as f:
        f.seek(42)
        f.write(b"\x04")
    before = path.read_bytes()
    bad = read_policy(path)
    assert not bad["ok"] and bad["error"] == "crc16_mismatch" and bad["seq"] is None
    assert bad["plan"]["passes"] == 1
    assert path.read_bytes() == before


def test_contract_is_immutable_validated_and_feedback_is_scoped(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"one")
    workspace = GlobalWorkspaceCortex(ephemeral=True)
    with closing(AkashicRawStore(ephemeral=True)) as raw:
        fleet = Fleet(tmp_path, ring=NixlSignalRing(ephemeral=True), workspace=workspace, akashic=raw)
        kwargs = dict(decision="sum", environment="py311", lease="lease1", diff="+ delta")
        first = fleet.seal(tmp_path, ["a.txt"], **kwargs)["sha256"]
        assert fleet.seal(tmp_path, ["a.txt"], **kwargs)["sha256"] == first
        second = fleet.seal(tmp_path, ["a.txt"], previous=first, **kwargs)["sha256"]
        assert second != first
        assert fleet.read(second)[0]["previous"] == first
        assert fleet.attend(first, tmp_path, SAFE)["recent_diff"] == ""
        assert fleet.attend(first, tmp_path, choose(levels()))["recent_diff"] == "+ delta"
        assert len(workspace.snapshot()["items"]) == 2
        fields = dict(assumption="sum", observed="NaN", patch="finite", evidence=b"private raw log")
        event = fleet.feedback(first, **fields)
        assert event["bytes"] <= 200 and "private" not in json.dumps(event)
        assert fleet.feedback(first, **fields)["inserted"] == 0
        assert fleet.attend(first, tmp_path, SAFE)["corrections"][0]["event"] == event["event"]
        assert not fleet.attend(second, tmp_path, SAFE)["corrections"]
        with pytest.raises(ValueError):
            fleet.feedback(first, **{**fields, "patch": "x" * 400})
        with pytest.raises(ValueError):
            fleet.seal(tmp_path, [str(path.resolve())], **kwargs)
        path.write_bytes(b"two")
        with pytest.raises(ValueError, match="stale"):
            fleet.attend(first, tmp_path, SAFE)
        with pytest.raises(ValueError):
            fleet.read("../a.txt")
        record = tmp_path / (first + ".lkv")
        record.write_bytes(record.read_bytes()[:-1] + bytes([record.read_bytes()[-1] ^ 1]))
        with pytest.raises(ValueError, match="digest"):
            fleet.read(first)


def test_cross_process_cli_and_disk_feedback(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    decision = repo / "d.txt"
    decision.write_bytes(b"bounded retries")
    store = tmp_path / "private"

    def run(task, *args):
        cmd = [sys.executable, "-m", "chimera_tp", "ouroboros", task, "--store", str(store), *args]
        result = subprocess.run(cmd, capture_output=True, timeout=30, check=True)
        return json.loads(result.stdout)

    seal = run("seal", "--decision", decision, "--lease", "test", "--environment", "py311",
               "--repo", repo, "d.txt")
    digest = seal["sha256"]
    msg = run("feedback", digest, "--assumption", "two", "--observed", "three",
              "--patch", "cap", "--evidence", decision)
    assert msg["inserted"] == 1
    result = run("attend", digest, "--repo", repo, "--ring", store / "missing")
    assert result["prefix"] == "bounded retries"
    assert result["corrections"][0]["event"] == msg["event"]
    assert result["policy"]["plan"]["mode"] == "unavailable"


def test_lastpage_recovery_is_atomic_on_bad_cas_and_missing_backing():
    pages = {"other": b"A" * 4096, "test.py": b"test"}
    cas = {hashlib.sha256(v).hexdigest(): v for v in pages.values()}
    with StigmergicEpigenome(ephemeral=True) as graph:
        graph.record_coedit("lab", ["a.py", "test.py"])
        pool = LastPage("lab", graph, fetch=cas.__getitem__, edge_bytes=4)
        pool.focus("b.py", pages)
        pool.focus("a.py", {"main": b"raw"})
        assert pool.pages["b.py"]["test.py"].codec == "raw"
        assert len(pool.pages["b.py"]["other"].data) < 4096
        pool.focus("c.py", {"active": b"focus"})
        assert pool.receipt()[2]["resident_payload_bytes"] == 0
        saved = pool.receipt()
        key = pool.pages["b.py"]["other"].sha256
        cas[key] = b"forged"
        with pytest.raises(ValueError):
            pool.focus("b.py")
        assert pool.receipt() == saved
        cas[key] = pages["other"]
        assert pool.focus("b.py") == pages
        assert pool.focus("c.py") == {"active": b"focus"}
        assert pool.focus("a.py") == {"main": b"raw"}


def test_public_policy_never_promotes_replay_on_surprise(tmp_path, monkeypatch, capsys):
    path = tmp_path / "nixl.bin"
    monkeypatch.setenv("CHIMERA_NIXL_RING", str(path))
    engine = ChimeraFrontierEngine(repo_root=tmp_path)
    with EndocrineSystem(path, initial_levels={"cytokine": 1}):
        assert read_policy(path, experiment=True)["plan"]["passes"] == 15
        assert cli.main(["policy", "--ring", str(path)]) == 0
        local = json.loads(capsys.readouterr().out)
        remote = engine.dispatch("ouroboros_policy", experiment=True)
        for observation in (remote, local):
            assert observation["plan"]["passes"] == 1
            assert observation["proposed_passes"] == 15
            assert observation["replay_guard"] == "quality_regression"
            assert observation["plan"]["mode"] == "surprise"
        assert status()["policy_max_passes"] == 1


def test_dispatch_no_arbitrary_path_and_no_heavy_import(tmp_path, monkeypatch, capsys):
    path = tmp_path / "no-such-ring"
    monkeypatch.setenv("CHIMERA_NIXL_RING", str(path))
    engine = ChimeraFrontierEngine(repo_root=tmp_path)
    assert engine.status()["lab_extensions"]["XXXIX"]["promotion"] == "lab"
    assert engine.dispatch("ouroboros_status") == status()
    assert "ouroboros_policy" in str(engine.open_abi_manifest())
    with EndocrineSystem(tmp_path / "other"):
        assert not engine.dispatch("ouroboros_policy", ring_path=str(tmp_path / "other"))["valid"]
    assert cli.main(["policy", "--ring", str(path)]) == 1
    assert json.loads(capsys.readouterr().out)["plan"]["passes"] == 1
    code = """
import sys
from chimera_tp.platform.frontier.ouroboros import status
from chimera_tp.platform.frontier.ouroboros.policy import read_policy
status()
read_policy()
assert not {'numpy', 'torch', 'transformers'}.intersection(sys.modules)
"""
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30, env=os.environ.copy())


def test_local_substrate_dispatch(tmp_path):
    from types import SimpleNamespace

    from chimera_tp.platform.substrate import PlatformSubstrate

    daemon = SimpleNamespace(
        ops_dir=str(tmp_path), node_name="lab", host="127.0.0.1", port=9780,
        http_addr=("127.0.0.1", 9780), _ephemeral_mode=True,
        config=SimpleNamespace(node_name="lab", role="workstation", peer_name="", peer_ipv4="",
                               listen_host="127.0.0.1", listen_port=9780),
        record_flow=lambda *a, **kw: None, authenticate_peer_request=lambda *a, **kw: False,
        active_edge_peer_base=lambda: "", peer_http_base=lambda: "", peer_base_url=lambda: "",
    )
    sub = PlatformSubstrate(daemon)
    try:
        rc, data = sub.handle_post(urlparse("/v1/frontier/dispatch"), b'{"action":"ouroboros_status"}', {})
        assert rc == 200 and data["stage"] == "lab" and not data["auto_activated"]
    finally:
        sub.close()


def test_benchmark_cli_and_refuse_overwrite(tmp_path, capsys):
    pytest.importorskip("numpy")
    path = tmp_path / "r.json"
    cmd = ["bench", "--repeats", "1", "--output", str(path)]
    assert cli.main(cmd) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] and set(result["results"]) == set(status()["experiments"])
    before = path.read_bytes()
    assert cli.main(cmd) == 2 and path.read_bytes() == before
