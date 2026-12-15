"""Large input proofs never rely on Git, timestamp equality, or a watcher."""
import hashlib
import os

import pytest

from chimera_tp.platform import verification_inputs as inputs


def write(root, name, body=b"example"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return path


def test_default_snapshot_accounts_for_working_tree_over_82_mib(tmp_path):
    for bucket in ("build", "dist", "source"):
        path = write(tmp_path, bucket + "/data.bin")
        with path.open("r+b") as stream:
            stream.truncate(28 << 20)
    manifest = {}
    initial = inputs.capture(tmp_path, ["test"], content_hashes=manifest)
    assert initial.reusable and initial.files == 3 and initial.size == 84 << 20
    assert set(manifest) == {"build/data.bin", "dist/data.bin", "source/data.bin"}
    assert inputs.capture(tmp_path, [], max_bytes=32 << 20).reason == "byte_limit"
    target = tmp_path / "build/data.bin"
    stamp = target.stat()
    with target.open("r+b") as stream:
        stream.seek(-1, os.SEEK_END)
        stream.write(b"!")
    os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert inputs.capture(tmp_path, ["test"]).key != initial.key


def test_same_time_tail_edit_invalidates_only_changed_ancestor_chain(tmp_path):
    tree = inputs.VerificationTree()
    leaf = write(tmp_path, "a/b/f.py", b"x" * 131072 + b"1")
    write(tmp_path, "a/c/f.py")
    write(tmp_path, "d/g.json")
    (tmp_path / "empty").mkdir()

    def scan():
        manifest = {}
        result = inputs.capture(tmp_path, ["test"], tree=tree, content_hashes=manifest)
        assert result.reusable
        fresh = inputs.capture(tmp_path, ["test"])
        assert fresh == result
        assert manifest["a/b/f.py"] == hashlib.sha256(leaf.read_bytes()).hexdigest()
        return result

    first = scan()
    assert tree.scanned == 6 and tree.reused == 0
    assert scan() == first and tree.reused == tree.scanned == 6
    stamp = leaf.stat()
    leaf.write_bytes(leaf.read_bytes()[:-1] + b"2")
    os.utime(leaf, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    second = scan()
    assert second != first and tree.reused == 3
    assert scan() == second and tree.reused == 6
    old = tmp_path / "empty"
    old.rename(tmp_path / "renamed")
    moved = scan()
    assert moved != second
    (tmp_path / "renamed").rename(old)
    assert scan() == second


@pytest.mark.parametrize("reason", ["entry_limit", "byte_limit", "disabled", "unreadable_inputs"])
def test_incomplete_scan_cannot_publish_manifest_or_updates(tmp_path, monkeypatch, reason):
    write(tmp_path, "a/file")
    write(tmp_path, "b/file")
    tree = inputs.VerificationTree()
    manifest = {}
    before = inputs.capture(tmp_path, [], tree=tree, content_hashes=manifest)
    assert before.reusable and len(manifest) == 2
    options = dict(entry_limit={"max_entries": 3}, byte_limit={"max_bytes": 8},
                   disabled={"disabled": "disabled"}, unreadable_inputs={})[reason]
    with monkeypatch.context() as context:
        if reason == "unreadable_inputs":
            def broken(*args, **kwargs):
                raise OSError("read failed")

            context.setattr(inputs.os, "scandir", broken)
        result = inputs.capture(tmp_path, [], tree=tree, content_hashes=manifest, **options)
        assert not result.reusable and result.reason == reason and manifest == {}
    assert inputs.capture(tmp_path, [], tree=tree) == before
    assert tree.scanned == tree.reused == 3


def test_policy_environment_exclusions_and_roots_are_still_bound(tmp_path, monkeypatch):
    tree = inputs.VerificationTree()
    for child in ("first", "second"):
        write(tmp_path / child, "file")
        write(tmp_path / child, "bin/product.dll")
    root = tmp_path / "first"
    initial = inputs.capture(root, ["one"], tree=tree)
    assert inputs.capture(root, ["two"], tree=tree) != initial
    assert inputs.capture(tmp_path / "second", ["one"], tree=tree) != initial
    assert inputs.capture(root, ["one"], tree=tree, generated_dirs=frozenset({"bin"})) != initial
    assert inputs.capture(root, ["one"], tree=tree) == initial
    monkeypatch.setenv("CHIMERA_TREE_FIXTURE", "new")
    assert inputs.capture(root, ["one"], tree=tree) != initial


def test_file_move_and_deletion_never_inherit_by_basename(tmp_path):
    tree = inputs.VerificationTree()
    left = write(tmp_path, "left/a", b"1")
    right = write(tmp_path, "right/a", b"2")
    first = inputs.capture(tmp_path, [], tree=tree)
    temp = tmp_path / "saved"
    left.rename(temp)
    right.rename(left)
    temp.rename(right)
    second = inputs.capture(tmp_path, [], tree=tree)
    assert first != second
    right.unlink()
    third = inputs.capture(tmp_path, [], tree=tree)
    assert third not in {first, second} and third.files == 1
    assert inputs.capture(tmp_path, []) == third


@pytest.mark.parametrize("limit,reason", [
    ({"max_entries": 4}, "entry_limit"), ({"max_bytes": 10}, "byte_limit"),
])
def test_late_refusal_never_opens_a_prefix(tmp_path, monkeypatch, limit, reason):
    write(tmp_path, "prefix", b"first")
    write(tmp_path, "z/a", b"next")
    write(tmp_path, "a/last", b"end")
    tree = inputs.VerificationTree()
    manifest = {"stale": "yes"}
    reads = []
    original = inputs._content

    def record(entry, *args):
        reads.append(entry.name)
        return original(entry, *args)

    monkeypatch.setattr(inputs, "_content", record)
    one = inputs.capture(tmp_path, [], tree=tree, content_hashes=manifest, **limit)
    two = inputs.capture(tmp_path, [], tree=tree, content_hashes=manifest, **limit)
    assert one.reason == two.reason == reason and one.key != two.key
    assert reads == [] and manifest == {} and tree.scanned == 0
    assert not one.reusable and one.files == one.size == 0
    accepted = inputs.capture(tmp_path, [], tree=tree, content_hashes=manifest, max_entries=5, max_bytes=12)
    assert accepted.reusable and accepted.files == 3 and accepted.size == 12
    assert sorted(reads) == ["a", "last", "prefix"] and len(manifest) == 3


def test_admission_is_not_content_evidence(tmp_path, monkeypatch):
    first = write(tmp_path, "first", b"aa")
    tail = write(tmp_path, "last", b"bb")
    initial = inputs.capture(tmp_path, [])
    original = inputs._content

    def mutate_after_listing(entry, *args):
        if entry.name == first.name:
            tail.write_bytes(b"longer than the admitted file")
        return original(entry, *args)

    monkeypatch.setattr(inputs, "_content", mutate_after_listing)
    manifest = {"old": "hash"}
    changed = inputs.capture(tmp_path, [], max_bytes=4, content_hashes=manifest)
    assert not changed.reusable and changed.key != initial.key and manifest == {}
    assert changed.reason == "unstable_read"
    assert inputs.capture(tmp_path, [], max_bytes=4).reason == "byte_limit"


def test_manifest_stays_in_original_sorted_order_at_exact_limits(tmp_path):
    expected = {"z.txt": b"1", "a/a": b"2", "b/z": b"3", "a/c": b"4", "empty": b""}
    for name, raw in expected.items():
        write(tmp_path, name, raw)
    hashes = {}
    report = inputs.capture(tmp_path, [], max_entries=7, max_bytes=4, content_hashes=hashes)
    assert report.reusable and report.files == 5 and report.size == 4
    assert list(hashes) == ["empty", "z.txt", "b/z", "a/a", "a/c"]
    assert hashes == {name: hashlib.sha256(raw).hexdigest() for name, raw in expected.items()}
