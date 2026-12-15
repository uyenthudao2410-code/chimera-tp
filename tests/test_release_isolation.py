"""Independent release bytes and content checks at the actual promotion boundary."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from chimera_tp.omega_spine import release_conductor as rc
from scripts import chimera_release_watcher as watcher


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def releases(tmp_path):
    src = tmp_path / "src"
    pkg = src / "chimera_tp"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_bytes(b"version = 1\n")
    modules = pkg / "omega_spine"
    modules.mkdir()
    for name in ("__init__", "hook_router", "release_conductor", "streamable_mcp"):
        (modules / (name + ".py")).write_bytes(b"seed = True\n")
    (src / "chimera_genesis.py").write_bytes(b"genesis = 1\n")
    root = tmp_path / "releases"
    core = rc.ReleaseConductor(releases_root=root)
    return core, src, root


def stage(core, src, name, **kw):
    outcome = core.stage_release(src, epoch=name, verify=False, **kw)
    assert outcome["ok"], outcome
    return Path(outcome["staged_dir"])


def test_same_timestamp_same_size_writes_are_confined_to_one_epoch(releases):
    core, src, root = releases
    left = stage(core, src, "left")
    right = stage(core, src, "right")
    core.deduplicate_releases()
    target = left / "chimera_tp/__init__.py"
    before = target.stat()
    target.write_bytes(b"version = 2\n")
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert target.stat().st_size == before.st_size
    assert target.stat().st_mtime_ns == before.st_mtime_ns
    for other in (src, right, stage(core, src, "third")):
        peer = other / "chimera_tp/__init__.py"
        assert peer.read_bytes() == b"version = 1\n"
        assert not peer.samefile(target)
    assert not (root / ".cas" / digest(b"version = 2\n")[:2] / digest(b"version = 2\n")).exists()


def test_incorrect_legacy_cas_bytes_cannot_enter_a_new_release(releases):
    core, src, root = releases
    name = "chimera_tp/__init__.py"
    correct = (src / name).read_bytes()
    expected = digest(correct)
    blob = root / ".cas" / expected[:2] / expected
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"version = 9\n")
    saved = stage(core, src, "fresh")
    assert (saved / name).read_bytes() == correct
    assert not blob.samefile(saved / name)


def test_second_publish_must_not_replace_an_epoch(releases):
    core, src, root = releases
    original = stage(core, src, "original")
    desired = core.write_desired_manifest("original", verify_first=False)
    assert desired["ok"]
    pinned = (root / "DESIRED_RELEASE.json").read_bytes()
    first = (original / "RELEASE_MANIFEST.json").read_bytes()
    (src / "chimera_tp/__init__.py").write_bytes(b"version = 9\n")
    result = core.stage_release(src, epoch="original", verify=False, write_desired=True)
    assert result["ok"] is False and result["error"] == "epoch_exists"
    assert (root / "DESIRED_RELEASE.json").read_bytes() == pinned
    assert (original / "RELEASE_MANIFEST.json").read_bytes() == first
    assert (original / "chimera_tp/__init__.py").read_bytes() == b"version = 1\n"


@pytest.mark.parametrize("what", ["source", "sidecar", "manifest", "extra", "received"])
def test_watcher_checks_bytes_before_any_os_changes(releases, monkeypatch, what):
    core, src, root = releases
    target = stage(core, src, "next")
    manifest = target / "RELEASE_MANIFEST.json"
    if what == "received":
        row = json.loads(manifest.read_bytes())
        row["received_at"] = row.pop("staged_at")
        manifest.write_text(json.dumps(row), encoding="utf8")
    published = core.write_desired_manifest("next", verify_first=False)
    assert published["ok"]
    assert published["manifest"]["manifest_sha256"] == digest(manifest.read_bytes())
    monkeypatch.setattr(watcher, "_probe_health", lambda *a, **kw: (False, {}))
    monkeypatch.setattr(watcher, "_apply_windows_schtask", lambda *a, **kw: pytest.fail("must not apply"))
    monkeypatch.setattr(watcher, "_apply_linux_systemd", lambda *a, **kw: pytest.fail("must not apply"))
    assert watcher.converge(root, dry_run=True)["ok"]
    if what == "source" or what == "received":
        (target / "chimera_tp/__init__.py").write_bytes(b"version = 9\n")
    elif what == "sidecar":
        (target / "chimera_genesis.py").write_bytes(b"genesis = 9\n")
    elif what == "manifest":
        manifest.write_bytes(manifest.read_bytes() + b" ")
    else:
        (target / "chimera_tp/extra.py").write_bytes(b"seed = 1\n")
    for dry in (True, False):
        result = watcher.converge(root, dry_run=dry)
        assert not result["ok"] and result["error"] == "release_integrity", result
        assert not core.receipt_path.exists()


def test_source_change_during_staging_blocks_publication(releases, monkeypatch):
    core, src, root = releases
    original = rc._compute_tree_manifest

    def change(pkg):
        result = original(pkg)
        if pkg == src / "chimera_tp":
            (pkg / "__init__.py").write_bytes(b"version = 2\n")
        return result

    monkeypatch.setattr(rc, "_compute_tree_manifest", change)
    result = core.stage_release(src, epoch="racy", verify=False, write_desired=True)
    assert not result["ok"] and result["error"] == "source_changed"
    assert not (root / "racy").exists()
    assert not core.desired_manifest_path.exists()


@pytest.mark.parametrize("changed", ["chimera_genesis.py", "chimera_tp/__init__.py"])
def test_unverified_write_cannot_relabel_damaged_products(releases, changed):
    core, src, root = releases
    target = stage(core, src, "drift")
    (target / changed).write_bytes(b"mutated = True\n")
    result = core.write_desired_manifest("drift", verify_first=False)
    assert not result["ok"] and result["error"] == "release_integrity"
    assert not (root / "DESIRED_RELEASE.json").exists()


@pytest.mark.parametrize("mode", ["restore", "wrong_source", "stale_observation", "wrong_witness", "solo"])
def test_cas_repair_detaches_without_writing_through_live_link(tmp_path, mode):
    from scripts import verify_release_store as store

    reference = tmp_path / "reference"
    witness = tmp_path / "live"
    reference.write_bytes(b"original")
    witness.write_bytes(b"modified")
    expected, observed = digest(reference.read_bytes()), digest(witness.read_bytes())
    cache = tmp_path / ".cas" / expected[:2] / expected
    cache.parent.mkdir(parents=True)
    if mode == "solo":
        cache.write_bytes(witness.read_bytes())
    else:
        os.link(witness, cache)
    before = store.inspect(tmp_path)
    assert not before["ok"] and before["count"] == 1 and before["mismatches"][0]["expected"] == expected
    original = witness.stat()
    if mode == "restore":
        result = store.restore(tmp_path, expected, observed, reference, witness)
        assert result["detached"] and result["links_after"] == 1
        assert store.inspect(tmp_path)["ok"] and cache.read_bytes() == b"original"
        assert not cache.samefile(witness)
    else:
        if mode == "wrong_source":
            reference.write_bytes(b"no match")
        if mode == "stale_observation":
            observed = "a" * 64
        with pytest.raises(ValueError):
            store.restore(tmp_path, expected, observed, reference, reference if mode == "wrong_witness" else witness)
        assert store.inspect(tmp_path) == before
    assert witness.read_bytes() == b"modified"
    assert os.path.samestat(original, witness.stat()) and witness.stat().st_mtime_ns == original.st_mtime_ns


@pytest.mark.parametrize("moment", ["while_polling", "after_apply", "rollback_target"])
def test_watch_for_changes_during_convergence(releases, monkeypatch, moment):
    core, src, root = releases
    old = stage(core, src, "safe")
    target = stage(core, src, "next")
    assert core.write_desired_manifest("next", rollback_epoch="safe", verify_first=False)["ok"]
    applied = []
    probes = []

    def bump(folder):
        (folder / "chimera_tp/__init__.py").write_bytes(b"version = 8\n")

    def check(url, epoch, **opts):
        probes.append(epoch)
        if len(probes) == 1 and moment == "while_polling":
            bump(target)
        if len(probes) == 2:
            if moment == "rollback_target":
                bump(old)
                return False, {}
            bump(target)
        return len(probes) > 1, {"pid": 123, "runtime_source_dir": str(root / epoch)}

    def apply(folder, **kw):
        applied.append(folder.name)
        return {"ok": True}

    monkeypatch.setattr(watcher, "_probe_health", check)
    monkeypatch.setattr(watcher, "_apply_windows_schtask", apply)
    monkeypatch.setattr(watcher, "_apply_linux_systemd", apply)
    result = watcher.converge(root)
    assert not result["ok"]
    if moment == "rollback_target":
        assert applied == ["next"] and not result["rolled_back"]
        assert result["rollback_apply"]["error"] == "rollback_failed"
    elif moment == "while_polling":
        assert applied == [] and not core.receipt_path.exists()
    else:
        assert applied == ["next", "safe"] and result["rolled_back"]
        assert result["error"] == "release_integrity"


@pytest.mark.parametrize("have_receipt", [True, False])
def test_same_live_pid_cannot_mask_changes_during_health_probe(releases, monkeypatch, have_receipt):
    core, src, root = releases
    target = stage(core, src, "current")
    desired = core.write_desired_manifest("current", verify_first=False)["manifest"]
    live = dict(pid=os.getpid(), runtime_source_dir=str(target))
    if have_receipt:
        receipt = dict(ok=True, rolled_back=False, live=live, epoch="current",
                       tree_sha256=desired["tree_sha256"], manifest_sha256=desired["manifest_sha256"])
        core.receipt_path.write_text(json.dumps(receipt), encoding="utf8")

    def report_live(*args, **kwargs):
        path = target / "chimera_tp/__init__.py"
        before = path.stat()
        path.write_bytes(b"version = 9\n")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return True, live

    monkeypatch.setattr(watcher, "_probe_health", report_live)
    result = watcher.converge(root)
    assert not result["ok"] and result["error"] == "release_integrity"
    if have_receipt:
        assert json.loads(core.receipt_path.read_bytes()) == receipt
    else:
        assert not core.receipt_path.exists()


def _publisher(core, src, name, method):
    if method == "directory":
        return lambda: core.stage_release(src, epoch=name, write_desired=True)
    if method == "wheel":
        import zipfile

        archive = src.parent / "test-1-py3-none-any.whl"
        with zipfile.ZipFile(archive, "x") as wheel:
            for path in src.rglob("*.py"):
                wheel.write(path, path.relative_to(src).as_posix())
        return lambda: core.stage_from_wheel(archive, epoch=name, write_desired=True)
    sender = rc.ReleaseConductor(releases_root=src.parent / "sender")
    stage(sender, src, name)
    payload = sender.pack_release_payload(name)
    return lambda: core.receive_release({**payload, "write_desired": True})


@pytest.mark.parametrize("method", ["directory", "wheel", "receive"])
def test_all_publishers_leave_existing_epochs_and_intent_alone(releases, method):
    core, src, root = releases
    target = stage(core, src, "active", write_desired=True)
    old = (target / "RELEASE_MANIFEST.json").read_bytes()
    intent = core.desired_manifest_path.read_bytes()
    (src / "chimera_tp/__init__.py").write_bytes(b"version = 9\n")
    result = _publisher(core, src, "active", method)()
    assert not result["ok"] and result["error"] == "epoch_exists", result
    assert (target / "chimera_tp/__init__.py").read_bytes() == b"version = 1\n"
    assert (target / "RELEASE_MANIFEST.json").read_bytes() == old
    assert core.desired_manifest_path.read_bytes() == intent


@pytest.mark.parametrize("method", ["directory", "wheel", "receive"])
def test_desired_publication_failure_is_not_reported_as_success(releases, monkeypatch, method):
    core, src, root = releases
    publish = _publisher(core, src, "new", method)
    original = core.write_desired_manifest

    def mutate(epoch, **kwargs):
        (root / epoch / "chimera_genesis.py").write_bytes(b"genesis = 9\n")
        return original(epoch, **kwargs)

    monkeypatch.setattr(core, "write_desired_manifest", mutate)
    result = publish()
    assert not result["ok"] and result["error"] == "release_integrity", result
    assert not result["desired"]["ok"] and not core.desired_manifest_path.exists()


@pytest.mark.parametrize("windows", [True, False])
def test_rtc_is_local_bound_and_never_sent_to_a_peer(releases, monkeypatch, windows):
    import base64
    import io
    import tarfile

    core, src, root = releases
    monkeypatch.setattr(rc, "_host_is_windows", lambda: windows)
    native, foreign = "chimera_tp/_bin/chimera-rtc.exe", "chimera_tp/_bin/chimera-rtc"
    if not windows:
        native, foreign = foreign, native
    (src / native).parent.mkdir()
    (src / native).write_bytes(b"rtc-local")
    (src / foreign).write_bytes(b"rtc-foreign")
    saved = stage(core, src, "rtc")
    assert (saved / native).read_bytes() == b"rtc-local"
    assert not (saved / foreign).exists()
    assert rc._collect_binary_receipts(saved)[native] == digest(b"rtc-local")
    payload = core.pack_release_payload("rtc")
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(payload["archive_b64"])), mode="r:gz") as tar:
        assert not {native, foreign}.intersection(tar.getnames())
    (saved / native).write_bytes(b"wrong-rtc")
    assert not core.write_desired_manifest("rtc", verify_first=False)["ok"]
    with pytest.raises(ValueError, match="changed"):
        core.pack_release_payload("rtc")


@pytest.mark.parametrize("name", ["chimera_genesis.py", "chimera_tp/__init__.py"])
def test_change_after_source_copy_rejects_stage(releases, monkeypatch, name):
    core, src, root = releases
    original = rc._compile_tree_py

    def mutate(*args, **kwargs):
        (src / name).write_bytes(b"changed = 1\n")
        return original(*args, **kwargs)

    monkeypatch.setattr(rc, "_compile_tree_py", mutate)
    result = core.stage_release(src, epoch="aftercopy")
    assert not result["ok"] and result["error"] == "source_changed"
    assert not (root / "aftercopy").exists()
