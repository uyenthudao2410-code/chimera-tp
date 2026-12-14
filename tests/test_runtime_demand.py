"""Import boundaries are part of the resident-memory contract."""
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chimera_tp
from chimera_tp import dashboard
from chimera_tp.omega_spine import OmegaSpineRuntime


def test_discovery_and_agent_inspection_do_not_construct_hook_state(tmp_path):
    source = r"""
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import chimera_tp.omega_spine as api
assert 'chimera_tp.omega_spine.streamable_mcp' not in sys.modules
assert set(api.__all__).issubset(dir(api))
root = Path(sys.argv[2])
repo = root / "work"
repo.mkdir()
(repo / "test_one.py").write_text("def test_ok(): pass\n")
rt = api.OmegaSpineRuntime(ops_dir=root / "ops", ephemeral=True)
try:
    r = rt.mcp.call_tool("chimera_hive_cortex", dict(
        repo=str(repo), action="agent_cycle", goal="inspect", changed_files=["test_one.py"]))
    assert r["ok"] and r["files_read"] == 1, r
    assert rt._hooks is None and rt._cortex is None
    assert api.resolve_safe_repo(str(repo)) == repo.resolve()
    assert 'chimera_tp.omega_spine.csharp_xray' not in sys.modules
    assert 'chimera_tp.omega_spine.hook_router' not in sys.modules
    assert not (root / "ops/omega_akashic.sqlite").exists()
finally:
    rt.close()
assert 'chimera_tp.omega_spine.hook_router' not in sys.modules
for name in api.__all__:
    assert getattr(api, name) is not None, name
from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
assert api.OmegaSpineRuntime is OmegaSpineRuntime
"""
    base = Path(chimera_tp.__file__).resolve().parents[1]
    subprocess.run([sys.executable, "-I", "-B", "-S", "-c", source, str(base), str(tmp_path)],
                   cwd=tmp_path, check=True, timeout=15)


def test_daemon_uses_same_defaults_without_loading_full_cli(tmp_path):
    source = r"""
import inspect
import sys
sys.path.insert(0, sys.argv[1])
from chimera_tp import __main__, daemon_entry
params = inspect.signature(daemon_entry.run_daemon)
calls = []
def capture(**kwargs):
    bound = params.bind(**kwargs)
    bound.apply_defaults()
    calls.append(bound.arguments)
    return 42
daemon_entry.run_daemon = capture
assert __main__.main(["daemon"]) == 42
assert "chimera_tp.cli" not in sys.modules
assert __main__.main(["daemon", "--ops-dir", "custom", "--no-seed", "--notify-ready"]) == 42
assert calls[1] == dict(ops_dir="custom", bind="", no_seed=True, no_tray=False, notify_ready=True)
from chimera_tp import cli
assert cli.main(["daemon"]) == 42
assert calls[0] == calls[2]
"""
    base = Path(chimera_tp.__file__).resolve().parents[1]
    subprocess.run([sys.executable, "-I", "-B", "-S", "-c", source, str(base)],
                   cwd=tmp_path, check=True, timeout=15)


def test_windows_pressure_uses_only_loaded_hooks(monkeypatch):
    from types import SimpleNamespace
    from chimera_tp.platform import substrate, zygote_worker

    calls = []

    class ColdRuntime:
        _hooks = None

        @property
        def hooks(self):
            calls.append("constructed")
            raise AssertionError("pressure must not trigger lazy imports")

    runtime = ColdRuntime()
    host = SimpleNamespace(
        daemon=SimpleNamespace(_omega_spine=runtime),
        _trim_tick=2, _frontier=None, _high_rss_streak=0, ephemeral=True,
    )
    monkeypatch.setattr(substrate, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(zygote_worker, "purge_process_memory", lambda **kw: dict(after_mib=47))
    substrate.PlatformSubstrate._trim_memory_if_needed(host, 75)
    assert not calls
    host._trim_tick = 5
    runtime._hooks = SimpleNamespace(trim_ephemeral_caches=lambda: calls.append("trimmed"))
    substrate.PlatformSubstrate._trim_memory_if_needed(host, 75)
    assert calls == ["trimmed"]


def test_one_owner_for_sessions_hooks_and_cortex(tmp_path, monkeypatch):
    from chimera_tp.platform import zygote_worker
    rt = OmegaSpineRuntime(ops_dir=tmp_path, ephemeral=True)
    try:
        monkeypatch.setattr(zygote_worker, "purge_process_memory", lambda **kw: None)
        dashboard.ChimeraDaemon._trim_daemon_memory(aggressive=True, omega_spine=rt)
        assert rt._hooks is None and rt._cortex is None
        with ThreadPoolExecutor(max_workers=6) as pool:
            loaded = list(pool.map(lambda n: rt.hooks if n % 2 else rt.mcp.cortex, range(18)))
        assert all(item is rt.hooks for item in loaded[1::2])
        assert all(item is rt.cortex for item in loaded[::2])
        assert rt.hooks.cortex is rt.mcp.cortex is rt.cortex
        assert rt.hooks.speculative_cache is rt.speculative_cache
        assert rt.hooks.sessions is rt.mcp.sessions is rt.sessions
        assert rt.hooks.read_dedup is rt.mcp.read_dedup
        assert rt.hooks.quota_shield is rt.quota_shield
    finally:
        rt.close()


def test_cold_blob_denial_does_not_open_stores_or_skip_veto_on_small_reads(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIMERA_DATA_BLOB_GUARD", "1")
    rt = OmegaSpineRuntime(ops_dir=tmp_path / "ops", ephemeral=True)
    path = tmp_path / "corpus.json"
    path.write_text('["' + "x" * 600_000 + '"]')
    payload = {
        "conversationId": "test-cold",
        "workspace": str(tmp_path),
        "toolCall": {
            "name": "read_file",
            "arguments": {"Path": str(path), "StartLine": 1, "EndLine": 60},
        },
    }
    try:
        router = rt.hooks
        result = router.handle_event("pre_tool_use", payload)
        assert result["decision"] == "deny" and result["data_blob_blocked"]
        assert rt._cortex is rt._mnemosyne is None
        assert router._mnemosyne_ref is router._prometheus_ref is None
        assert not list(tmp_path.rglob("*.sqlite"))

        class Veto:
            def check_veto_or_dead_end(self, *args):
                return {"matched": True, "reason": "fixture", "severity": "block"}

        router._exo_mnemosyne_ref = Veto()
        path.write_text("[]")
        result = router.handle_event("pre_tool_use", payload)
        assert result["decision"] == "deny" and result["blocked_by_veto"]
    finally:
        rt.close()


def test_ephemeral_services_never_fall_back_to_global_stores(monkeypatch):
    from chimera_tp.platform import mnemosyne, prometheus

    def unexpected():
        raise AssertionError("unexpected shared store access")

    monkeypatch.setattr(mnemosyne, "get_mnemosyne_core", unexpected)
    monkeypatch.setattr(prometheus, "get_prometheus_core", unexpected)
    rt = OmegaSpineRuntime(ephemeral=True)
    root = rt._ops_dir
    try:
        assert rt.mcp._audit_db_path() == root / "omega_akashic.sqlite"
        assert not rt.mcp._audit_db_path().exists()
        with ThreadPoolExecutor(max_workers=6) as pool:
            refs = list(pool.map(lambda _: (rt.hooks._get_mnemosyne(), rt.hooks._get_prometheus()), range(12)))
        mn, prom = refs[0]
        assert mn._ephemeral and prom.data_dir == root / "prometheus"
        assert prom._galileo is prom._axioms is prom._epoch is prom._oracle is None
        summary, leases = prom.session_primer()
        assert not leases
        assert not list(prom.data_dir.glob("*.sqlite"))
        with ThreadPoolExecutor(max_workers=4) as pool:
            ledgers = list(pool.map(lambda _: prom.axioms, range(8)))
        assert all(ledger is prom.axioms for ledger in ledgers)
        assert summary == prom.axioms.birth_primer_summary(max_chars=420)
        assert prom._galileo is prom._epoch is prom._oracle is None
        assert all(a is mn and b is prom for a, b in refs)
        assert rt.hooks.cortex.db_path == root / "omega_akashic.sqlite"
    finally:
        rt.close()
    assert not root.exists()
