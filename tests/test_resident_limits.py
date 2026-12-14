"""Regression coverage for long-lived service memory and wire contracts."""
from concurrent.futures import ThreadPoolExecutor
import gzip
import sqlite3
import urllib.request

import pytest

from chimera_tp.autopilot import OpsConfig
from chimera_tp.dashboard import ChimeraDaemon
from chimera_tp.omega_spine import akashic_cortex, quota_shield
from chimera_tp.platform import remote_assets


def test_deferred_store_opens_once_on_real_demand_and_learns_repair(tmp_path, monkeypatch):
    from chimera_tp.omega_spine.runtime import OmegaSpineRuntime

    original = sqlite3.connect
    opened = []
    runtime = OmegaSpineRuntime(ops_dir=tmp_path, ephemeral=True)
    path = tmp_path / "omega_akashic.sqlite"

    def connected(name, *args, **kwargs):
        if str(name) == str(path):
            opened.append(name)
        return original(name, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connected)
    try:
        cortex = runtime.cortex
        cortex.record_tool_outcome("ci", str(tmp_path), "shell", {"cmd": "python -V"}, True)
        cortex.record_tool_outcome("ci", str(tmp_path), "shell", {"cmd": "python -m tests"},
                                   False, error="TypeError: expected number")
        assert not opened and not path.exists()
        with ThreadPoolExecutor(max_workers=6) as pool:
            refs = list(pool.map(lambda _: cortex._conn, range(30)))
        assert len(opened) == 1 and all(ref is refs[0] for ref in refs)
        assert path.is_file()
        assert cortex.record_tool_outcome("ci", str(tmp_path), "shell", {"cmd": "python -V"}, True)
    finally:
        runtime.close()
    with pytest.raises(sqlite3.ProgrammingError):
        cortex.status()
    db = sqlite3.connect(path)
    try:
        assert db.execute("SELECT count(*) FROM immune_antibodies").fetchone() == (1,)
    finally:
        db.close()


def test_deferred_close_and_failed_open_do_not_leave_a_connection(tmp_path, monkeypatch):
    path = tmp_path / "unopened.sqlite"
    store = akashic_cortex.AkashicCortex(path, defer_open=True)
    store.close()
    store.close()
    assert not path.exists()
    store = akashic_cortex.AkashicCortex(path, defer_open=True)
    with monkeypatch.context() as patch:
        def fail(conn):
            raise sqlite3.OperationalError("forced schema failure")

        patch.setattr(store, "_init_schema", fail)
        with pytest.raises(sqlite3.OperationalError):
            store.status()
        assert store._database is None
    try:
        assert store.status()["db_path"] == str(path)
    finally:
        store.close()


def test_repeated_successes_leave_no_pending_state_and_decay_is_per_conversation(tmp_path):
    cortex = akashic_cortex.AkashicCortex(tmp_path / "events.db")

    def call(cid, path, ok):
        return cortex.record_tool_outcome(
            cid, str(tmp_path), "edit_file", {"path": path}, ok, error="TypeError: incorrect value"
        )

    try:
        for i in range(1000):
            call(str(i), "a.py", True)
        assert not cortex._recent_failures
        call("test", "a.py", False)
        for _ in range(4):
            call("test", "b.py", True)
            call("other", "a.py", True)
        assert call("test", "a.py", True)
        assert not cortex._recent_failures
        call("expired", "a.py", False)
        for _ in range(5):
            call("expired", "b.py", True)
        assert not cortex._recent_failures
        assert call("expired", "a.py", True) is None
    finally:
        cortex.close()


def test_bound_unmatched_failures_preserve_newest_and_discard_full_payloads(tmp_path):
    cortex = akashic_cortex.AkashicCortex(tmp_path / "failures.db")
    try:
        for i in range(akashic_cortex._MAX_PENDING_CONVERSATIONS + 2):
            cortex.record_tool_outcome(str(i), str(tmp_path), "shell",
                                       {"cmd": "python -c " + "x" * 24000}, False,
                                       error="ValueError: malformed\n" + "y" * 24000)
        assert len(cortex._recent_failures) == akashic_cortex._MAX_PENDING_CONVERSATIONS
        record = next(iter(cortex._recent_failures.values()))[1][0]
        assert "cmd_str" not in record and "error" not in record
        assert len(record["cmd_digest"]) == 32
        for key, kept in [("0", False), (str(i), True)]:
            match = cortex.record_tool_outcome(key, str(tmp_path), "shell",
                                               {"cmd": "python -V"}, True)
            assert bool(match) is kept
    finally:
        cortex.close()


def test_long_command_labels_are_bounded_and_only_match_their_own_family(tmp_path):
    cortex = akashic_cortex.AkashicCortex(tmp_path / "long.db")
    huge = "p" * 120_000
    try:
        cortex.record_tool_outcome(huge, str(tmp_path), "shell", {"cmd": huge + "1"}, False,
                                   error="TypeError: wrong argument")
        key, (_, records) = next(iter(cortex._recent_failures.items()))
        assert len(key[0]) < 128 and len(records[0]["cmd_family"]) < 128
        assert not cortex.record_tool_outcome(huge, str(tmp_path), "shell", {"cmd": huge + "2"}, True)
        assert cortex.record_tool_outcome(huge, str(tmp_path), "shell", {"cmd": huge + "1"}, True)
        assert len(akashic_cortex._command_family("git " + huge)) < 128
        assert not cortex._recent_failures
    finally:
        cortex.close()


def test_quota_identity_does_not_start_a_version_probe(monkeypatch):
    import socket
    import subprocess
    from chimera_tp.omega_spine.quota_shield import QuotaShieldEngine

    def unexpected(*args, **kw):
        raise AssertionError("unexpected lookup")

    def unavailable():
        raise OSError("hostname unavailable")

    monkeypatch.setattr(subprocess, "Popen", unexpected)
    monkeypatch.setattr(socket, "gethostname", unexpected)
    monkeypatch.setenv("CHIMERA_NODE_NAME", "configured")
    assert QuotaShieldEngine(node_name="explicit").node_name == "explicit"
    assert QuotaShieldEngine().node_name == "configured"
    monkeypatch.delenv("CHIMERA_NODE_NAME")
    monkeypatch.setattr(socket, "gethostname", lambda: "workstation")
    assert QuotaShieldEngine().node_name == "workstation"
    monkeypatch.setattr(socket, "gethostname", unavailable)
    assert QuotaShieldEngine().node_name == "local"


def test_turn_summary_matches_full_status_without_materializing_session_lists():
    qs = quota_shield.QuotaShieldEngine(ephemeral_bios=True)
    for weight in [0, .9, 1.2]:
        qs._used_weight = weight * qs.cliff_budget
        summary = qs.record_turn_transaction(ops_collapsed=7)
        status = qs.status()
        assert set(summary) == {"posture", "used_5h", "cliff_budget", "pct_of_cliff",
                                "recommended_max_workers"}
        assert summary == {key: status[key] for key in summary}
    assert status["stats"]["turn_transactions"] == 3
    assert status["stats"]["turn_ops_collapsed"] == 21


def test_page_cache_preserves_content_and_invalidates_peer_changes(monkeypatch):
    from chimera_tp.platform import remote_mobile_ui

    remote_assets._page.cache_clear()
    original = remote_assets._render
    calls = []

    def count(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(remote_assets, "_render", count)
    options = dict(peers=["a", "b<&", "Máy"], default_peer="a", hub_name="</script>")
    expected = remote_mobile_ui.render_remote_html(**options)
    with ThreadPoolExecutor(max_workers=4) as pool:
        pages = pool.map(lambda _: remote_assets.remote_page(compressed=True, **options), range(8))
        assert all(gzip.decompress(body) == expected for body in pages)
    assert remote_assets.remote_page(compressed=False, **options) == expected
    assert calls == ["render_remote_html"]
    options["peers"].reverse()
    updated = remote_assets.remote_page(compressed=False, **options)
    assert updated != expected and updated == remote_mobile_ui.render_remote_html(**options)
    assert remote_assets._page.cache_info().currsize == 1
    assert remote_assets.render_icon_svg() == remote_mobile_ui.render_icon_svg()
    assert remote_assets.render_manifest_json() == remote_mobile_ui.render_manifest_json()
    assert remote_assets.render_apple_touch_icon_png() == remote_mobile_ui.render_apple_touch_icon_png(180)


def test_single_gzip_layer_and_opt_out_at_the_live_handler(tmp_path):
    config = OpsConfig(
        node_name="test", role="server", dashboard_bind="127.0.0.1:0",
        beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0,
        immortal_v4_port=0, immortal_v6_port=-1, warp_port=-1, edge_proxy_port=-1,
        nat_punch_port=0, phantom_enabled=False, peer_ipv4="", peer_ipv6="",
        allowed_query_roots=[str(tmp_path)], search_roots=[], edge_targets={},
        tquota_admin_url="http://127.0.0.1:0", daily_time="99:99",
    )
    daemon = ChimeraDaemon(config=config, ops_dir=tmp_path / "ops").start()
    try:
        url = f"http://127.0.0.1:{daemon.http_addr[1]}/remote/"
        pages = []
        for accept, encoded in [("gzip", True), ("identity", False), ("br, gzip;q=0", False)]:
            req = urllib.request.Request(url, headers={"Accept-Encoding": accept})
            with urllib.request.urlopen(req, timeout=10) as res:
                body = res.read()
                assert (res.headers.get("Content-Encoding") == "gzip") is encoded
                assert len(body) == int(res.headers["Content-Length"])
                pages.append(gzip.decompress(body) if encoded else body)
        assert pages[0].startswith(b"<!doctype html>") and len(set(pages)) == 1
    finally:
        daemon.close()
