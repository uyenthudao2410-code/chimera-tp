"""Integration checks for Evolution adapters; all state and transports are fixtures."""
from contextlib import closing, contextmanager
from email.message import Message
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse
import base64
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request

import pytest

from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer
from chimera_tp.platform import agent_probe
from chimera_tp.platform.substrate import PlatformSubstrate


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "chimera_evolution_audit.py"
AUDIT = "/v1/evolution/audit"
COOLDOWNS = "/v1/egress/cooldowns"
FETCH = "/v1/egress/fetch"
OPERATOR_ROUTES = (("GET", AUDIT), ("GET", COOLDOWNS), ("POST", COOLDOWNS), ("POST", FETCH))
HOST = {"Host": "127.0.0.1:9780"}
ORIGIN = "http://127.0.0.1:9780"
ALLOW = "api.example.com"
EAGER_NAMES = ("chimera_bootstrap", "chimera_xray_batch", "chimera_surgical_bundle",
               "chimera_atomic_patch", "chimera_commit_verify", "chimera_hive_cortex")


def _unexpected_io(*args, **kwargs):
    raise AssertionError("unexpected network or registry access in a fixture")


@pytest.fixture
def substrate(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIMERA_AKASHIC_DB", str(tmp_path / "missing.sqlite"))
    monkeypatch.delenv("CHIMERA_OPERATOR_HOSTS", raising=False)
    monkeypatch.delenv("CHIMERA_COOPERATIVE_EGRESS_ALLOWLIST", raising=False)
    cfg = SimpleNamespace(node_name="fixture-win", role="workstation", peer_ipv4="192.0.2.20",
                          peer_dashboard_port=9780)
    daemon = SimpleNamespace(_ephemeral_mode=True, config=cfg, ops_dir=tmp_path,
                             record_flow=lambda *a, **kw: None, authenticate_peer_request=_unexpected_io,
                             http_addr=("127.0.0.1", 9780), peer_http_base=lambda: "http://192.0.2.20:9780",
                             active_edge_peer_base=lambda: "http://127.0.0.1:9789")
    sub = PlatformSubstrate(daemon)
    monkeypatch.setattr(sub.egress, "_l7_dial", _unexpected_io)
    monkeypatch.setattr(sub, "capabilities", lambda: {})
    try:
        yield sub
    finally:
        sub.close()


def _request(sub, method, path, headers=HOST, client_ip="127.0.0.1", body=None):
    if method == "GET":
        return sub.handle_get(urlparse(path), headers, client_ip=client_ip)
    return sub.handle_post(urlparse(path), json.dumps(body or {}).encode(), headers, client_ip=client_ip)


@pytest.mark.parametrize("method,path", OPERATOR_ROUTES)
def test_operator_admission_rejects_nonlocal_or_forwarded_requests(substrate, method, path):
    def denied(headers, error, client_ip="127.0.0.1"):
        assert _request(substrate, method, path, headers, client_ip) == (403, {"ok": False, "error": error})

    denied({**HOST, "X-Chimera-Peer-Auth": "fixture", "X-Forwarded-For": "127.0.0.1"},
           "local_operator_required", "192.0.2.45")
    for headers in ({}, {"Host": ""}, {"Host": "127.0.0.1:bad"}, {"Host": "outside.example"}):
        denied(headers, "untrusted_host")
    for host in ("chimera.local", "app.chimera.local"):
        denied({"Host": host}, "virtual_host_denied")
    denied({**HOST, "Origin": "http://outside.example"}, "cross_origin_denied")
    for header in ("X-Forwarded-Host", "X-Forwarded-For", "Forwarded", "X-Chimera-Vhost-Hop"):
        denied({**HOST, header: ""}, "forwarded_request_denied")
    for name, value, error in (("Host", HOST["Host"], "untrusted_host"),
                               ("Origin", ORIGIN, "cross_origin_denied")):
        duplicated = Message()
        duplicated["Host"] = HOST["Host"]
        if name == "Origin":
            duplicated["Origin"] = value
        duplicated[name.lower()] = value
        denied(duplicated, error)


@pytest.mark.parametrize("path", (COOLDOWNS, FETCH))
def test_operator_post_without_socket_ip_fails_closed(substrate, path):
    assert substrate.handle_post(urlparse(path), b"{}", HOST) == (
        403, {"ok": False, "error": "local_operator_required"})


@pytest.mark.parametrize("path", (AUDIT, COOLDOWNS))
def test_operator_get_admits_loopback_with_trusted_host(substrate, path):
    for ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
        for headers in (HOST, {**HOST, "Origin": ORIGIN}):
            status, body = _request(substrate, "GET", path, headers, ip)
            assert status == 200 and body["ok"] is True


def test_operator_paths_never_enter_virtual_host_dispatch(substrate, monkeypatch):
    monkeypatch.setattr(substrate.registry, "list_apps", _unexpected_io)
    monkeypatch.setattr(substrate, "merged_apps", _unexpected_io)
    monkeypatch.setattr(urllib.request, "build_opener", _unexpected_io)
    for method in ("GET", "POST"):
        for path in (AUDIT, COOLDOWNS, FETCH):
            status, content_type, raw = substrate.handle_host_proxy(method, path + "?x=fixture",
                                                                   {"Host": "app.chimera.local"})
            assert (status, content_type, json.loads(raw)) == (
                403, "application/json", {"ok": False, "error": "virtual_host_denied"})


def test_cooperative_routes_require_operator_allowlist(substrate, monkeypatch):
    for path in (COOLDOWNS, FETCH):
        assert _request(substrate, "POST", path, body={"allowlist": [ALLOW]}) == (
            403, {"ok": False, "error": "cooperative_allowlist_not_configured"})
    monkeypatch.setenv("CHIMERA_COOPERATIVE_EGRESS_ALLOWLIST", ALLOW)
    status, result = _request(substrate, "POST", COOLDOWNS,
                              body={"cooldowns": {ALLOW: 30, "outside.example": 30}})
    assert status == 200 and result["ok"] and (result["imported"], result["rejected"]) == (1, 1)
    assert set(result["cooldowns"]) == {ALLOW}
    assert set(_request(substrate, "GET", COOLDOWNS)[1]["cooldowns"]) == {ALLOW}


def test_cooperative_fetch_policy_cannot_be_set_in_request_body(substrate, monkeypatch):
    monkeypatch.setenv("CHIMERA_COOPERATIVE_EGRESS_ALLOWLIST", f"{ALLOW},127.0.0.1")
    for url, error in (
        ("https://outside.example/read", "host_not_allowlisted"),
        ("http://127.0.0.1/read", "nonpublic_target"),
        (f"https://{ALLOW}/read?token=ghp_" + "0" * 24, "chimera_dlp_secret_leak_blocked"),
    ):
        status, result = _request(substrate, "POST", FETCH, body={
            "url": url, "allowlist": ["outside.example", "127.0.0.1"],
            "_transport": "fixture override", "_allow_loopback_for_test": True,
        })
        assert status == 403 and not result["ok"] and result["error"] == error
        assert result["body_b64"] == ""


def test_cooperative_fetch_wraps_truncated_body_and_does_not_follow_redirect(substrate, monkeypatch):
    monkeypatch.setenv("CHIMERA_COOPERATIVE_EGRESS_ALLOWLIST", ALLOW)
    calls = []
    payload = b"data" * 18000

    def upstream(method, parts, host, port, headers, timeout, loopback):
        assert (method, host, port, loopback) == ("GET", ALLOW, 443, False)
        calls.append(parts.path)
        if parts.path == "/read":
            return 200, [(f"x-fixture-{i}", "v") for i in range(65)], payload
        if parts.path == "/redirect":
            return 302, [("Location", f"https://{ALLOW}/unexpected")], b""
        pytest.fail("upstream redirect must never be followed")

    monkeypatch.setattr(substrate.egress, "_l7_dial", upstream)
    status, body = _request(substrate, "POST", FETCH, {**HOST, "Origin": ORIGIN},
                            body={"url": f"https://{ALLOW}/read", "_transport": "ignored"})
    assert status == body["status"] == 200 and body["ok"] and body["body_truncated"]
    assert len(body["headers"]) == 64 and base64.b64decode(body["body_b64"], validate=True) == payload[:65536]
    status, body = _request(substrate, "POST", FETCH, body={"url": f"https://{ALLOW}/redirect"})
    assert status == 200 and body["status"] == 302 and body["ok"]
    assert body["headers"] == [["location", f"https://{ALLOW}/unexpected"]]  # JSON metadata, not an HTTP redirect.
    assert calls == ["/read", "/redirect"]


def test_genesis_phantom_requires_active_listener_for_the_signed_peer(substrate):
    daemon = substrate.daemon
    direct = daemon.peer_http_base()
    forward = daemon.active_edge_peer_base()
    pin = {"ring": 1, "url": direct}
    resolve = substrate._resolve_genesis_phantom_route

    assert resolve(pin) is None
    client = {"connected": True, "mode": "PHANTOM_5MS_DIRECT", "listeners": {9780: 9789}}
    daemon._phantom_client = SimpleNamespace(status=lambda: client)
    assert resolve(pin) == forward
    for invalid in ({**pin, "ring": 2}, {**pin, "url": direct.replace("http:", "https:")},
                    {**pin, "url": "http://192.0.2.21:9780"}, {**pin, "url": "http://192.0.2.20:9999"}):
        assert resolve(invalid) is None
    client["connected"] = False
    assert resolve(pin) is None
    daemon._phantom_client = None
    server = {"sessions": [{"punched": False}], "reverse_listeners": {"9780": 9789}}
    daemon._phantom_srv = SimpleNamespace(stats=lambda: server)
    assert resolve(pin) is None
    server["sessions"][0]["punched"] = True
    assert resolve(pin) == forward
    server["reverse_listeners"]["9780"] = 9980
    assert resolve(pin) is None
    for active, listener in ((direct, 9780), (ORIGIN, 9780), ("http://192.0.2.21:9789", 9789)):
        daemon.active_edge_peer_base = lambda: active
        server["reverse_listeners"]["9780"] = listener
        assert resolve(pin) is None


@pytest.fixture
def mcp_workspace(tmp_path, monkeypatch):
    db_path = tmp_path / "private-akashic-fixture.sqlite"
    repo = tmp_path / "private-repo-fixture"
    repo.mkdir()
    monkeypatch.setenv("CHIMERA_AKASHIC_DB", str(db_path))
    monkeypatch.setattr(urllib.request, "build_opener", _unexpected_io)
    probe = object.__new__(agent_probe.OmniProbeBatchEngine)
    monkeypatch.setattr(agent_probe, "get_default_agent_bus", lambda: SimpleNamespace(probe=probe))
    return StreamableMcpServer(), repo, db_path


def _xray(mcp, repo, *ops):
    result = mcp.call_tool("chimera_xray_batch", {"repo": str(repo), "max_bytes": 7600, "ops": list(ops)})
    assert result["ok"] and result["count"] == len(ops)
    return result["results"]


@pytest.mark.parametrize("alias", ("sqlite_ro", "sqlite", "sql"))
def test_mcp_sql_aliases_are_read_only_and_repo_confined(mcp_workspace, alias):
    mcp, repo, _ = mcp_workspace
    path = repo / "fixture rows.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE records (value INTEGER)")
        db.execute("INSERT INTO records VALUES (42)")
    before = path.read_bytes()
    (repo.parent / path.name).write_bytes(before)
    good, *denied, traversal = _xray(mcp, repo,
        {"op": alias, "path": path.name, "sql": "SELECT value FROM records"},
        *({"op": alias, "db": path.name, "sql": sql} for sql in (
            "INSERT INTO records VALUES (99)", "DROP TABLE records", "PRAGMA user_version = 7")),
        {"op": alias, "db": "../" + path.name, "sql": "SELECT value FROM records"})
    assert good["ok"] and good["rows"] == [{"value": 42}] and good["db"] == path.name
    assert all(not row["ok"] and row["error"] in ("readonly_sql_only", "sqlite_read_failed") for row in denied)
    assert not traversal["ok"] and "escapes repository root" in traversal["error"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("alias", ("tala_delta_slice", "delta_slice"))
def test_mcp_delta_aliases_round_trip_within_repo(mcp_workspace, alias):
    mcp, repo, _ = mcp_workspace
    base = "old\r\nkeep\r\n"
    raw = "new\r\nkeep\r\ncafé\n".encode()
    (repo / "fixture.txt").write_bytes(raw)
    (repo.parent / "fixture.txt").write_bytes(b"out of scope")
    spec = {"op": alias, "base_text": base, "base_sha256": sha256(base.encode()).hexdigest()}
    delta, denied = _xray(mcp, repo, {**spec, "path": "fixture.txt"}, {**spec, "path": "../fixture.txt"})
    assert delta["ok"] and delta["target_sha256"] == sha256(raw).hexdigest()
    assert agent_probe.apply_delta_hunks(base, delta["hunks"]).encode() == raw
    assert not denied["ok"] and "escapes repository root" in denied["error"]


def test_mcp_still_does_not_delegate_http_get(mcp_workspace):
    mcp, repo, _ = mcp_workspace
    result, = _xray(mcp, repo, {"op": "http_get", "url": "https://example.invalid/fixture"})
    assert not result["ok"] and result["error"] == "Unsupported xray op: http_get"


@contextmanager
def _akashic(path, repos):
    store = AkashicCortex(path)
    try:
        with closing(sqlite3.connect(path)) as db, db:
            db.executemany("INSERT INTO symbol_capsules (repo, rel_path, symbol, file_sha256, summary, "
                           "invariants_json, stale, updated_at) VALUES (?, 'a.py', 'f', 'sha', "
                           "'private-fixture-summary', '[]', 0, ?)", [(r, i) for i, r in enumerate(repos, 1)])
            db.execute("INSERT INTO immune_antibodies (error_sig, fix_hint, file_pattern, repo, confidence, "
                       "created_at, updated_at, expires_at) VALUES ('^^^^^^', 'private-fixture-hint', 'a.py', "
                       "?, 0.9, 1, 1, ?)", (repos[0], time.time() + 3600))
        yield path
    finally:
        store.close()


def _rows(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA quick_check(1)").fetchone() == ("ok",)
        return tuple(db.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
                     for table in ("symbol_capsules", "immune_antibodies"))


def _assert_sanitized(record, *markers):
    wire = json.dumps(record, ensure_ascii=True).lower()
    for marker in ("private-fixture-summary", "private-fixture-hint", *markers):
        assert json.dumps(marker.lower(), ensure_ascii=True)[1:-1] not in wire


@pytest.mark.parametrize("populated", (False, True))
def test_hive_audit_uses_repo_scoped_read_without_initializing_cortex(mcp_workspace, populated):
    mcp, repo, path = mcp_workspace
    other = repo.parent / "private-caller.sqlite"
    trajectory = repo.parent / "private-caller.jsonl"
    trajectory.write_text(json.dumps({"repo": str(repo), "action": {"type": "read"}}) + "\n", encoding="utf-8")
    with _akashic(other, [str(repo / "other"), str(repo / "unrelated")]):
        def audit(action):
            return mcp.call_tool("chimera_hive_cortex", {
                "action": action, "repo": str(repo), "db_path": str(other), "akashic_db": str(other),
                "trajectory_paths": [str(trajectory)],
            })

        if populated:
            with _akashic(path, [str(repo), str(repo / "other")]):
                wal = path.with_name(path.name + "-wal")
                before = (path.read_bytes(), wal.read_bytes())
                detox, rem = audit("akashic_detox_dryrun"), audit("rem_audit")
                assert (path.read_bytes(), wal.read_bytes()) == before
                for counts in (detox, rem["akashic"]):
                    assert counts["ok"] and counts["db_exists"] and counts["dry_run"]
                    assert counts["scope"] == "repo" and counts["capsules_total"] == counts["antibodies_total"] == 1
        else:
            detox, rem = audit("akashic_detox_dryrun"), audit("rem_audit")
            assert detox == {"ok": True, "dry_run": True, "db_exists": False, "scope": "repo"}
            assert not rem["akashic"]["db_exists"] and not path.exists()
    assert mcp._cortex is None and rem["ok"] and rem["trajectories"]["records"] == 0
    _assert_sanitized((detox, rem), repo.name, path.name, other.name, trajectory.name)


@pytest.fixture
def cli(tmp_path):
    def run(*flags):
        # Fail before any transport opens even if --live/--apply mutual exclusion regresses.
        runner = ("import runpy,sys; from unittest.mock import patch\n"
                  "with patch('urllib.request.build_opener', side_effect=AssertionError('fixture network denied')):\n"
                  "    runpy.run_path(sys.argv.pop(1), run_name='__main__')\n")
        return subprocess.run([sys.executable, "-c", runner, str(CLI), *map(str, flags)], cwd=ROOT,
                              env={**os.environ, "CHIMERA_AKASHIC_DB": str(tmp_path / "unused.sqlite")},
                              capture_output=True, text=True, timeout=20)
    return run


LEGACY_REPOS = ("e:/dev/private-fixture", "E:\\DEV\\PRIVATE-FIXTURE\\", "/fixture/other")


def _receipt(proc, output, exit_code):
    assert proc.returncode == exit_code, (proc.stdout, proc.stderr)
    record = json.loads(output.read_bytes())
    assert record == json.loads(proc.stdout)
    return record


def test_cli_dry_run_preserves_open_wal_and_refuses_missing_sidecars(cli, tmp_path):
    path, output = tmp_path / "private-source.sqlite", tmp_path / "private-receipt.json"
    wal, shm = (path.with_name(path.name + suffix) for suffix in ("-wal", "-shm"))
    with _akashic(path, LEGACY_REPOS):
        assert wal.is_file() and shm.is_file()
        before = (path.read_bytes(), wal.read_bytes())
        record = _receipt(cli("--dry-run", "--akashic-db", path, "--json-out", output), output, 0)
        assert record["ok"] and record["dry_run"] and record["rem"]["akashic"]["capsules_merged"] == 1
        assert (path.read_bytes(), wal.read_bytes()) == before
        _assert_sanitized(record, path.name, *LEGACY_REPOS)
    assert not wal.exists() and not shm.exists()
    before = path.read_bytes()
    record = _receipt(cli("--dry-run", "--akashic-db", path, "--json-out", output), output, 1)
    assert not record["ok"] and record["rem"]["akashic"]["error"] == "read_only_wal_sidecars_missing"
    assert not wal.exists() and not shm.exists() and path.read_bytes() == before


def test_cli_rejects_invalid_offline_apply_and_output_targets(cli, tmp_path):
    path = tmp_path / "private-source.sqlite"
    with _akashic(path, LEGACY_REPOS):
        pass
    before = path.read_bytes()
    wal = path.with_name(path.name + "-wal")
    guarded = ("--apply-detox", "--i-confirm-daemon-upgrade", "--akashic-db", path)
    invalid_flags = (
        ("--apply-detox", "--akashic-db", path),
        (*guarded, "--live"),
        (*guarded, "--dry-run"),
        ("--apply-detox", "--i-confirm-daemon-upgrade"),
        ("--backup-out", tmp_path / "backup.sqlite"),
        (*guarded, "--backup-out", path),
        (*guarded, "--backup-out", wal),
        (*guarded, "--json-out", path),
        (*guarded, "--json-out", wal),
    )
    for flags in invalid_flags:
        result = cli(*flags)
        assert result.returncode == 2 and "error:" in result.stderr, (flags, result.stdout, result.stderr)
        assert path.read_bytes() == before and not wal.exists()


def test_cli_offline_backup_apply_checkpoint_and_restore(cli, tmp_path):
    path, backup, output = (tmp_path / f"private-{name}" for name in ("source.sqlite", "backup.sqlite", "receipt.json"))
    with _akashic(path, LEGACY_REPOS):
        before = _rows(path)
    assert not path.with_name(path.name + "-wal").exists()
    record = _receipt(cli("--apply-detox", "--i-confirm-daemon-upgrade", "--akashic-db", path,
                          "--backup-out", backup, "--json-out", output), output, 0)
    assert record["ok"] and not record["dry_run"] and not record["live_observation"]
    assert record["backup_verified"] and record["apply_committed"] and record["post_check"] == "ok"
    checkpoint = record["checkpoint"]
    assert checkpoint["ok"] and checkpoint["journal_family"] == "wal" and checkpoint["integrity"] == "ok"
    assert "path" not in checkpoint and "path" not in record["akashic"]
    assert record["akashic"]["capsules_merged"] == record["akashic"]["antibodies_quarantined"] == 1
    _assert_sanitized(record, path.name, backup.name, output.name, *LEGACY_REPOS)
    assert _rows(backup) == before
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        expected = [(r,) for r in sorted((LEGACY_REPOS[0], LEGACY_REPOS[2]))]
        assert db.execute("SELECT repo FROM symbol_capsules ORDER BY repo").fetchall() == expected
        assert db.execute("SELECT expires_at FROM immune_antibodies").fetchall() == [(0.0,)]
    restored = tmp_path / "restored.sqlite"
    shutil.copyfile(backup, restored)
    assert restored.read_bytes() == backup.read_bytes() and _rows(restored) == before
    restored_api = tmp_path / "restored-api.sqlite"
    with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(restored_api)) as dest:
            source.backup(dest)
    assert _rows(restored_api) == before


def test_fresh_process_keeps_exact_eager_tools_and_lazy_evolution_modules(tmp_path):
    script = f"""
import sys
import chimera_tp.platform.substrate
from chimera_tp.omega_spine.streamable_mcp import EAGER_SUPER_TOOLS
assert tuple(tool['name'] for tool in EAGER_SUPER_TOOLS) == {EAGER_NAMES!r}
loaded = {{f'chimera_tp.platform.{{name}}' for name in (
    'rem_dreamer', 'synapse_unifier', 'genesis.triad_planner', 'frontier') if f'chimera_tp.platform.{{name}}' in sys.modules}}
assert not loaded, loaded
"""
    proc = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=20,
                          env={**os.environ, "CHIMERA_AKASHIC_DB": str(tmp_path / "unused.sqlite")})
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
