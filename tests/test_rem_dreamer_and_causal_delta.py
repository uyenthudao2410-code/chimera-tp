from contextlib import closing
from hashlib import sha256
import json
import sqlite3

import pytest

from chimera_tp.omega_spine.akashic_cortex import AkashicCortex
from chimera_tp.platform.agent_probe import OmniProbeBatchEngine as AgentProbe, apply_delta_hunks
from chimera_tp.platform.rem_dreamer import (
    audit_cartridge_metabolism,
    audit_trajectories,
    run_rem_cycle,
    synthesize_egraph_macros,
)


def test_metabolism_distinguishes_evidence_and_zero_hit_traffic():
    def item(status="unverified", *, count=0, stale=False, enabled=True):
        return {"enabled": enabled, "evidence": {"verification_status": status, "sample_count": count,
                                                 "stale": stale, "metrics": {"private_raw": "not exported"}}}

    beacon = {"zero_weight": {"daemon_rss_bytes": 20 * 2**20, "daemon_peak_rss_bytes": 81 * 2**20},
              "boot_token": "must not be exported", "cartridges": {
                  "connect": item("verified", count=2), "egress_membrane": item("verified", count=3),
                  "expired": item("verified", count=1, stale=True), "unverified": item(count=2),
                  "dormant": item(), "off": item(enabled=False),
              }}
    report = audit_cartridge_metabolism(beacon, egress_stats={"connect_tunnels": 5, "cache_hits": 0})
    assert report["verified"] == ["connect"]
    assert report["verified_evidence_count"] == 2 and report["verified_busy_zero_hit_count"] == 1
    assert report["busy_zero_hit"] == ["egress_membrane"]
    assert report["stale_or_unverified_with_samples"] == ["expired", "unverified"]
    assert report["dormant_candidates"] == ["dormant"] and report["counts"]["disabled"] == 1
    assert report["rss_mib"] == 20 and report["peak_rss_mib"] == 81 and report["peak_over_budget"]
    assert report["deployment_asserted"] is False and report["zero_samples_prove_dormancy"] is False
    assert "not exported" not in str(report)
    assert audit_cartridge_metabolism({})["peak_over_budget"] is None
    assert audit_cartridge_metabolism(beacon, egress_stats={"l7_cooperative": {"requests": 5, "hits": 1}})["busy_zero_hit"] == []


def test_observations_distinguish_idle_tunnels_from_l7_and_never_remove_cartridges():
    from datetime import datetime, timedelta, timezone
    from scripts.chimera_evolution_audit import _compare_samples

    beacon = {"cartridges": {
        "cold": {"evidence": {"sample_count": 0}},
        "unknown": {"evidence": {}}, "running": {"evidence": {"sample_count": 3}},
    }}
    stats = dict(connect_tunnels=70, l7_cooperative=dict(requests=0, hits=0))
    report = audit_cartridge_metabolism(beacon, egress_stats=stats)
    assert report["zero_samples"] == ["cold"] and report["zero_sample_count"] == 1
    assert report["l7_hit_rate_pct"] is None
    stats["l7_cooperative"] = dict(requests=8, hits=2)
    assert audit_cartridge_metabolism(beacon, egress_stats=stats)["l7_hit_rate_pct"] == 25
    now = datetime.now(timezone.utc)
    nodes = {"local": dict(ok=True, node_name="a", zero_sample_names=["cold", "other"])}
    previous = dict(schema="chimera.evolution.audit.v1", live_observation=True,
                    observed_at=now.isoformat(), nodes={"local": dict(nodes["local"], zero_sample_names=["cold"])})
    short = _compare_samples(nodes, previous, now + timedelta(days=29))
    assert short["nodes"]["local"]["review_after_30_days"] == []
    long = _compare_samples(nodes, previous, now + timedelta(days=31))
    assert long["nodes"]["local"]["review_after_30_days"] == ["cold"]
    assert not long["auto_quarantine"]
    nodes["local"]["node_name"] = "b"
    assert not _compare_samples(nodes, previous, now + timedelta(days=31))["nodes"]["local"]["comparable"]


def test_trajectory_manifest_anonymizes_and_preserves_only_types(tmp_path):
    data = tmp_path / "private-file-label.jsonl"
    rows = [
        {"repo": repo, "action": {"type": kind, "edits": ["private-diff"]},
         "prompt": "private-prompt", "verify_cmd": "private-command", "verified": True}
        for repo, kind in [("E:/Private/Repo", "read"), (r"e:\PRIVATE\REPO", "regex_search")] * 3
    ] + [
        {"repo_name": "private-repo-leaf", "action": {"tool": "read_file"}},
        {"repo_name": "private-repo-leaf", "action_type": "private-unknown-action"},
    ]
    data.write_bytes(b"\n".join(json.dumps(row).encode() for row in rows) + b"\n" + b"x" * 70_000 + b"\n!\n")
    out = audit_trajectories([data, tmp_path / "missing"], max_files=1, max_cu_budget=99)
    assert out["records"] == 8 and out["reported_verified"] == 6 and out["repo_count"] == 2
    assert sorted(out["repo_counts"].values()) == [2, 6]
    assert out["action_type_counts"] == {"read": 4, "regex_search": 3, "other": 1}
    assert out["recurring_patterns"][0] == {"action_type_sequence": ["read", "regex_search"], "count": 3}
    assert out["overlong_rows"] == out["invalid_rows"] == 1 and out["files_limited"]
    assert out["training_manifest"] == {"state": "shadow", "cu_budget_limit": 5.0, "cu_used": 0.0,
                                        "cloud_dispatched": False, "auto_activated": False}
    assert "private" not in str(out).lower()
    scoped = audit_trajectories([data], repo="E:/private/repo", max_lines_per_file=7)
    assert scoped["records"] == 6 and scoped["out_of_scope_rows"] == 1 and scoped["truncated_files"] == 1
    proposals = synthesize_egraph_macros(out["recurring_patterns"], max_proposals=9)
    assert len(proposals) == 3
    assert all(p["requires_holdout_gate"] and not p["executed"] and not p["auto_activated"] for p in proposals)
    assert not synthesize_egraph_macros([{"action_type_sequence": ["run_command", "read"], "count": 8}])


def test_rem_akashic_uses_fixture_ro_snapshot_and_never_creates_a_store(tmp_path):
    missing = tmp_path / "not-created.sqlite"
    assert not run_rem_cycle(akashic_db_path=missing)["akashic"]["db_exists"] and not missing.exists()
    store = AkashicCortex(tmp_path / "existing.sqlite")
    try:
        store.put_symbol_capsule("E:/Private/Repo", "module.py", "hash", "name", "hidden summary", ["private"])
        store.put_symbol_capsule("e:/another", "module.py", "hash", "name", "another summary", [])
        before = store.db_path.read_bytes()
        report = run_rem_cycle(akashic_db_path=store.db_path, repo="E:/PRIVATE/Repo")
        assert report["ok"] and report["akashic"]["dry_run"] and report["akashic"]["scope"] == "repo"
        assert "hidden summary" not in str(report) and report["akashic"]["capsules_total"] == 1
        assert store.db_path.read_bytes() == before
    finally:
        store.close()


@pytest.fixture
def db_file(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    path = repo / "index #1.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE records (value TEXT)")
        db.executemany("INSERT INTO records VALUES (?)", [("ok",)] * 120 + [("x" * 51_000,)])
    return path


def _query(path, sql, **kwargs):
    probe = object.__new__(AgentProbe)
    return probe._op_sqlite_ro({"db": path.name, "sql": sql, **kwargs}, path.parent, confine_to_base=True)


@pytest.mark.parametrize("sql", ["", "SELECT 1; SELECT 2", "SELECT 1;;", "PRAGMA user_version = 8",
                                 "PRAGMA journal_mode = WAL", "PRAGMA query_only = OFF", "ANALYZE",
                                 "EXPLAIN INSERT INTO records VALUES ('fixture')",
                                 "WITH cte(x) AS (SELECT 'fixture') DELETE FROM records",
                                 "SELECT load_extension('fixture')", "ATTACH DATABASE ':memory:' AS scratch"])
def test_sqlite_does_not_allow_writes_extensions_or_multiple_statements(db_file, sql):
    before = db_file.read_bytes()
    result = _query(db_file, sql)
    assert not result["ok"] and result["error"] in ("readonly_sql_only", "sqlite_read_failed")
    assert db_file.read_bytes() == before


def test_sqlite_json_parameters_are_bound_without_interpolation(db_file):
    before = db_file.read_bytes()
    literal = "x'; SELECT 123; --"
    assert _query(db_file, "SELECT ? AS text", params=[literal])["rows"] == [{"text": literal}]
    assert _query(db_file, "SELECT :n AS n", params={"n": 42})["rows"] == [{"n": 42}]
    for bad in ([], 4, {"missing": 1}, [{}], [2**64], ["x"] * 129):
        assert _query(db_file, "SELECT :n", params=bad)["error"] == "invalid_sql_params"
    assert db_file.read_bytes() == before


def test_sqlite_inspection_and_serialized_payload_bounds(db_file):
    assert _query(db_file, "SELECT ';' AS marker;")["rows"] == [{"marker": ";"}]
    assert _query(db_file, "PRAGMA quick_check(1)")["rows"] == [{"quick_check": "ok"}]
    assert _query(db_file, "PRAGMA journal_mode")["rows"] == [{"journal_mode": "delete"}]
    assert _query(db_file, "WITH n AS (SELECT 6 AS v) SELECT sum(v) AS total FROM n")["rows"] == [{"total": 6}]
    rows = _query(db_file, "SELECT value FROM records ORDER BY rowid", limit=1000)
    assert rows["count"] == 100 and rows["truncated"]
    for sql in (
        "SELECT value FROM records ORDER BY rowid DESC",
        "SELECT printf('%50000s', 'x') AS value",
        "SELECT printf('%50000s', 'x') || printf('%50000s', 'x') AS value",
    ):
        large = _query(db_file, sql)
        assert large["ok"] and large["truncated"] and len(json.dumps(large)) <= 32 * 1024
    assert _query(db_file, "SELECT x'ff00' AS raw, 1e999 AS unrepresentable")["rows"] == [
        {"raw": {"hex": "ff00"}, "unrepresentable": None}]


def test_path_confinement_on_resolved_paths_and_required_base(db_file, tmp_path):
    outside = tmp_path / "outside.sqlite"
    outside.write_bytes(db_file.read_bytes())
    probe = object.__new__(AgentProbe)
    for path in (str(outside), "../outside.sqlite"):
        assert probe._op_sqlite_ro({"db": path}, db_file.parent, confine_to_base=True)["error"] == "path_outside_repo"
        assert probe._op_delta_slice({"path": path}, db_file.parent)["error"] == "path_outside_repo"
    assert probe._op_delta_slice({"path": str(db_file)}, None)["error"] == "path_outside_repo"
    link = db_file.parent / "link.sqlite"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("fixture symlink creation not permitted")
    assert probe._op_sqlite_ro({"db": link.name}, db_file.parent, confine_to_base=True)["error"] == "path_outside_repo"
    assert probe._op_delta_slice({"path": link.name}, db_file.parent)["error"] == "path_outside_repo"


@pytest.mark.parametrize("base,target", [("one\r\nrm\nkeep\r\nlast", "one\r\nkeep\r\nnew\nlast\r\n"),
                                         ("", "inserted\r\n"), ("removed", ""), ("old\r\n", "café\u2028new")])
def test_causal_delta_actions_round_trip_exact_utf8(tmp_path, base, target):
    path = tmp_path / "lines.txt"
    raw = target.encode("utf-8")
    path.write_bytes(raw)
    before = sha256(base.encode()).hexdigest()
    after = sha256(raw).hexdigest()
    probe = object.__new__(AgentProbe)
    _, delta = probe._exec_one(0, {"op": "tala_delta_slice", "path": path.name, "base_text": base,
                                  "base_sha256": before}, tmp_path)
    assert delta["ok"] and delta["prefix_edits_observed"] == 0
    assert delta["base_sha256"] == before and delta["target_sha256"] == after
    assert apply_delta_hunks(base, delta["hunks"]).encode("utf-8") == raw == path.read_bytes()
    assert delta["base_bytes"] == len(base.encode()) and delta["target_bytes"] == len(raw)
    _, unchanged = probe._exec_one(1, {"op": "delta_slice", "path": path.name, "base_sha256": after}, tmp_path)
    assert unchanged["ok"] and unchanged["unchanged"] and unchanged["hunks"] == []


def test_causal_delta_rejects_stale_binary_oversize_and_unverifiable_base(tmp_path):
    path = tmp_path / "lines.txt"
    probe = object.__new__(AgentProbe)
    def delta(**opts):
        return probe._op_delta_slice({"path": path.name, **opts}, tmp_path)
    path.write_text("target", encoding="utf-8")
    assert delta()["error"] == "base_text_required"
    assert delta(base_text="other", base_sha256="0" * 64)["error"] == "base_sha256_mismatch"
    assert delta(base_text="other", base_sha256=sha256(b"target").hexdigest())["error"] == "base_sha256_mismatch"
    assert delta(base_text="x", base_sha256="invalid")["error"] == "invalid_base_sha256"
    assert delta(base_text="café" * 150_000)["error"] == "base_too_large"
    assert delta(base_text="\0")["error"] == "binary_or_non_utf8_unsupported"
    for content in (b"start\0end", b"\xff"):
        path.write_bytes(content)
        assert delta(base_sha256=sha256(content).hexdigest())["error"] == "binary_or_non_utf8_unsupported"
    path.write_bytes(b"x" * 70_000)
    assert delta(base_text="")["error"] == "delta_output_too_large"
    path.write_bytes(b"x" * (512 * 1024 + 1))
    assert delta(base_text="")["error"] == "target_too_large"
    path.write_bytes(b"after\n" + b"same\n" * 2500 + b"end after\n")
    assert delta(base_text="before\n" + "same\n" * 2500 + "end before\n")["error"] == "delta_complexity_limit"
