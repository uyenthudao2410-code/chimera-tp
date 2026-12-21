"""Local operator opt-in must not follow a different daemon release."""
from __future__ import annotations

import hashlib
import json
import os

import pytest

from chimera_tp.daemon_entry import _load_batch_policy
from chimera_tp.platform.batch_policy import configured_mode


@pytest.fixture
def policy(tmp_path, monkeypatch):
    monkeypatch.delenv("CHIMERA_BATCH_MODE", raising=False)
    # Track direct changes made by the service even if the key was originally absent.
    monkeypatch.setenv("CHIMERA_BATCH_MODE", "legacy")
    monkeypatch.delenv("CHIMERA_BATCH_MODE")
    ops = tmp_path / "ops"
    release = tmp_path / "candidate"
    ops.mkdir()
    release.mkdir()
    raw = json.dumps({"epoch": release.name, "py_files": 391}).encode()
    (release / "RELEASE_MANIFEST.json").write_bytes(raw)
    spec = {"mode": "lab", "epoch": release.name, "manifest_sha256": hashlib.sha256(raw).hexdigest()}
    return ops, release, spec


@pytest.mark.parametrize("mode", ["lab", "shadow", "legacy"])
def test_daemon_mode_is_scoped_to_release(policy, mode):
    ops, release, spec = policy
    (ops / "daemon-batch.json").write_text(json.dumps(dict(spec, mode=mode)))
    _load_batch_policy(ops, release)
    assert os.environ["CHIMERA_BATCH_MODE"] == configured_mode() == mode


@pytest.mark.parametrize("explicit", ["legacy", "shadow", "", "unknown"])
def test_environment_override_wins(policy, monkeypatch, explicit):
    ops, release, spec = policy
    (ops / "daemon-batch.json").write_text(json.dumps(spec))
    monkeypatch.setenv("CHIMERA_BATCH_MODE", explicit)
    _load_batch_policy(ops, release)
    assert os.environ["CHIMERA_BATCH_MODE"] == explicit


@pytest.mark.parametrize("change", ["missing", "other", "malformed", "duplicate", "extra",
                                    "oversize", "other-mode", "changed-manifest",
                                    "missing-manifest", "wrong-epoch", "malformed-manifest"])
def test_bad_operator_config_leaves_default(policy, change):
    ops, release, spec = policy
    manifest = release / "RELEASE_MANIFEST.json"
    if change == "other":
        spec["epoch"] = "rollback"
    elif change == "extra":
        spec["extra"] = "unexpected"
    elif change == "other-mode":
        spec["mode"] = "activate"
    elif change == "changed-manifest":
        manifest.write_bytes(manifest.read_bytes() + b" ")
    elif change == "missing-manifest":
        manifest.rename(release / "standby.json")
    elif change in ("wrong-epoch", "malformed-manifest"):
        raw = b'{"epoch": "unrelated"}' if change == "wrong-epoch" else b"{"
        manifest.write_bytes(raw)
        spec["manifest_sha256"] = hashlib.sha256(raw).hexdigest()
    raw = json.dumps(spec)
    if change == "malformed":
        raw = "{"
    elif change == "duplicate":
        raw = '{"mode":"shadow",' + raw[1:]
    elif change == "oversize":
        raw += " " * 2048
    if change != "missing":
        (ops / "daemon-batch.json").write_text(raw)
    _load_batch_policy(ops, release)
    assert "CHIMERA_BATCH_MODE" not in os.environ
    assert configured_mode() == "legacy"
