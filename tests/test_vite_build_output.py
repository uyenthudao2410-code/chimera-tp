import base64
import hashlib
import io
import json
from pathlib import Path
from unittest.mock import patch
import zipfile

import pytest

from chimera_tp.adapters import vite, vite_output
from chimera_tp.adapters.vite_worker import inventory, tree_digest


SOURCE = hashlib.sha256(b"staged inputs").hexdigest()


def artifact(public, generated, *, manifest_override=None):
    files = {**inventory(public), **{name: hashlib.sha256(data).hexdigest()
                                     for name, data in generated.items()}}
    files.update(manifest_override or {})
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("tree.json", json.dumps({"input_sha256": SOURCE, "files": files}))
        for name, data in generated.items():
            archive.writestr("generated/" + name, data)
    raw = stream.getvalue()
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
            "base64": base64.b64encode(raw).decode()}, tree_digest(files)


def test_fresh_output_is_complete_and_equal_rebuild_keeps_file_identity(tmp_path):
    web = tmp_path / "web"
    public = web / "public"
    public.mkdir(parents=True)
    (public / "photo.jpg").write_bytes(b"static bytes already held by the sender")
    output = web / "dist"
    blob, digest = artifact(public, {"index.html": b"entry", "assets/index.js": b"generated"})
    with vite_output.output_lock(web) as state:
        for expected in ("installed", "identical"):
            candidate = state / "candidate"
            candidate.mkdir(exist_ok=True)
            result = vite_output.restore(blob, public, candidate, input_sha256=SOURCE, output_sha256=digest)
            assert (result["files"], result["public_reused"], result["returned_files"]) == (3, 1, 2)
            before = inventory(output) if output.exists() else None
            assert vite_output.install(candidate, output, state, before) == expected
            assert tree_digest(inventory(output)) == digest
            stamp = (output / "index.html").stat()
            if expected == "installed":
                identity = (stamp.st_ino, stamp.st_mtime_ns)
            else:
                assert (stamp.st_ino, stamp.st_mtime_ns) == identity


@pytest.mark.parametrize("bad", ["../outside", "C:/outside", "dir\\outside", "CON", "a?b", "a/b."])
def test_invalid_return_path_cannot_escape_stage(tmp_path, bad):
    public, dest = tmp_path / "public", tmp_path / "stage"
    public.mkdir()
    dest.mkdir()
    blob, digest = artifact(public, {"index.html": b"good", bad: b"unexpected"})
    with pytest.raises(ValueError):
        vite_output.restore(blob, public, dest, input_sha256=SOURCE, output_sha256=digest)
    assert not (tmp_path / "outside").exists()


def test_semantic_hash_checked_after_transport_hash_passes(tmp_path):
    public = tmp_path / "public"
    dest = tmp_path / "stage"
    public.mkdir()
    dest.mkdir()
    blob, digest = artifact(public, {"index.html": b"wrong"}, manifest_override={"index.html": "a" * 64})
    with pytest.raises(ValueError, match="differs from the worker"):
        vite_output.restore(blob, public, dest, input_sha256=SOURCE, output_sha256=digest)


def test_failed_publish_restores_current_and_previous_and_recovers_interrupted_rename(tmp_path):
    web = tmp_path / "web"
    output = web / "dist"
    output.mkdir(parents=True)
    (output / "index.html").write_text("current")
    with vite_output.output_lock(web) as state:
        previous = state / "previous"
        previous.mkdir()
        (previous / "index.html").write_text("older")
        candidate = state / "candidate"
        candidate.mkdir()
        (candidate / "index.html").write_text("next")
        initial = inventory(output)
        real_rename = Path.rename

        def rename(path, target):
            if path == candidate:
                raise PermissionError("simulated sharing violation")
            return real_rename(path, target)

        with patch.object(Path, "rename", rename), pytest.raises(PermissionError, match="sharing"):
            vite_output.install(candidate, output, state, initial)
        assert inventory(output) == initial
        assert (previous / "index.html").read_text() == "older"
        assert vite_output.install(candidate, output, state, initial) == "installed"
        assert (output / "index.html").read_text() == "next"
        assert (previous / "index.html").read_text() == "current"
        output.rename(state / "saved-next")
    with vite_output.output_lock(web):
        assert (output / "index.html").read_text() == "current"


def test_pinned_mismatch_is_rejected_before_job_submission(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    with patch.object(vite, "submit", side_effect=AssertionError("unexpected remote build")):
        result = vite.run(tmp_path, [], install=True, expected_dist="0" * 64)
    assert result == {"ok": False, "state": "deferred", "error": "reference_dist_changed"}
    assert not (web / "dist").exists()


def test_simultaneous_external_change_preserved(tmp_path):
    web = tmp_path / "web"
    output = web / "dist"
    output.mkdir(parents=True)
    index = output / "index.html"
    index.write_text("old")
    initial = inventory(output)
    with vite_output.output_lock(web) as state:
        candidate = state / "candidate"
        candidate.mkdir()
        (candidate / "index.html").write_text("new")
        index.write_text("written by another builder")
        with pytest.raises(RuntimeError, match="changed dist"):
            vite_output.install(candidate, output, state, initial)
        assert index.read_text() == "written by another builder"
