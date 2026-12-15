"""Check the operator's view of live, requested and last applied releases."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import chimera_release_watcher as watcher


@pytest.fixture
def observation(tmp_path, monkeypatch):
    root = tmp_path / "releases"
    target = root / "v57"
    (target / "chimera_tp").mkdir(parents=True)
    desired = dict(epoch=target.name, rollback_epoch="v56", tree_sha256="b" * 64)
    live = dict(runtime_source_dir=str(target), pid=8127, mcp_tools=6, rss_mib=49)
    receipt = dict(**desired, live=dict(live), ok=True, rolled_back=False)
    (root / "DESIRED_RELEASE.json").write_text(json.dumps(desired), encoding="utf8")
    path = root / "RELEASE_RECEIPT.json"
    path.write_text(json.dumps(receipt), encoding="utf8")
    monkeypatch.setattr(watcher, "_probe_health_once", lambda *a, **k: (True, live))
    monkeypatch.setattr(watcher, "audit_windows_schtask", lambda **k: {"ok": True})
    monkeypatch.setattr(watcher, "audit_soak_task", lambda **k: {"ok": True, "present": False})
    monkeypatch.setattr(watcher, "_windows_session_parity", lambda *a: {"same_session": True})
    monkeypatch.setattr(watcher, "audit_linux_systemd_dropins",
                        lambda *a, **k: {"compact_index_cache_configured": True})
    return root, live, path, receipt


def audit(root):
    before = {p: p.read_bytes() for p in root.rglob("*.json")}
    status = watcher.audit_preflight(root)
    assert {p: p.read_bytes() for p in root.rglob("*.json")} == before
    return status


def test_audit_accepts_current_and_legacy_receipts(observation):
    root, live, path, receipt = observation
    for version in ("present", "legacy"):
        if version == "legacy":
            receipt.pop("tree_sha256")
            path.write_text(json.dumps(receipt), encoding="utf8")
        report = audit(root)
        assert report["clean"] is True
        assert report["receipt"]["state"] == "current"
        assert report["receipt"]["pid"] == live["pid"]
        assert report["receipt"]["epoch"] == "v57"
        assert report["receipt"]["tree_bound"] is (version == "present")


@pytest.mark.parametrize("change", [
    {"epoch": "v5"}, {"rollback_epoch": "v55"}, {"tree_sha256": "a" * 64},
    {"ok": False}, {"rolled_back": True}, {"live": {"pid": 123}},
    {"live": {"pid": True}}, {"live": None}, {"live": []},
])
def test_audit_rejects_divergence_even_if_beacon_is_healthy(observation, change):
    root, _, path, receipt = observation
    receipt.update(change)
    path.write_text(json.dumps(receipt), encoding="utf8")
    status = audit(root)
    assert status["clean"] is False
    assert any(f.startswith("receipt:") for f in status["findings"])


@pytest.mark.parametrize("text", [
    "", "{", "null", "[]", "9", '{"ok":true,"ok":false}',
    '{"epoch":"v57","value":NaN}', '{"epoch":"v57","value":Infinity}',
    '{"epoch":"v57","value":-Infinity}', '{"epoch":"v57","value":1e999}',
])
@pytest.mark.parametrize("filename", ["DESIRED_RELEASE.json", "RELEASE_RECEIPT.json"])
def test_invalid_release_record_never_passes_audit(observation, filename, text):
    root, *_ = observation
    (root / filename).write_text(text, encoding="utf8")
    assert not audit(root)["clean"]
    if filename == "DESIRED_RELEASE.json":
        assert "desired:invalid" in audit(root)["findings"]
    else:
        assert audit(root)["receipt"]["state"] == "invalid"


def test_live_epoch_and_path_are_compared_with_the_actual_release_root(observation):
    root, live, *_ = observation
    for other in (root / "v5", root.parent / "other" / "v57"):
        live["runtime_source_dir"] = str(other)
        assert "live:release_mismatch" in audit(root)["findings"]


def test_unavailable_probe_cannot_return_a_clean_audit(observation, monkeypatch):
    root, *_ = observation

    def offline(*a, **k):
        raise OSError("offline")

    monkeypatch.setattr(watcher, "_probe_health_once", offline)
    assert "live:unreachable" in audit(root)["findings"]


def test_missing_receipt_and_unmanaged_checkouts(observation):
    root, live, _, _ = observation
    elsewhere = root.parent / "unmanaged"
    elsewhere.mkdir()
    assert audit(elsewhere)["receipt"]["state"] == "unmanaged"
    (elsewhere / "DESIRED_RELEASE.json").write_text('{"epoch": "v57"}', encoding="utf8")
    live["runtime_source_dir"] = str(elsewhere / "v57")
    assert "receipt:missing" in audit(elsewhere)["findings"]


def test_already_healthy_does_not_invent_a_rollout(observation, monkeypatch):
    root, live, path, receipt = observation
    receipt["epoch"] = "v56"
    path.write_text(json.dumps(receipt), encoding="utf8")
    before = path.read_bytes()
    monkeypatch.setattr(watcher, "_probe_health", lambda *a, **k: (True, live))
    for dry in (True, False):
        result = watcher.converge(root, dry_run=dry)
        assert result["action"] == "already_converged"
        assert result["receipt"]["state"] == "stale"
        assert path.read_bytes() == before


def test_actual_rollout_records_desired_tree_and_matching_process(observation, monkeypatch):
    root, live, path, _ = observation
    replies = iter(((False, {}), (True, live)))
    monkeypatch.setattr(watcher, "_probe_health", lambda *a, **k: next(replies))
    monkeypatch.setattr(watcher, "_apply_windows_schtask", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(watcher, "_apply_linux_systemd", lambda *a, **k: {"ok": True})
    receipt = watcher.converge(root)
    assert receipt == json.loads(Path(path).read_bytes())
    assert receipt["tree_sha256"] == "b" * 64
    assert audit(root)["clean"]
