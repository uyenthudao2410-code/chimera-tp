"""Correctness and negative cases for versioned source measurements."""
import hashlib
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from chimera_tp.omega_spine import source_facts as module
from chimera_tp.omega_spine import source_scan as scan
from chimera_tp.platform import syntax_worker


@pytest.fixture()
def store(monkeypatch):
    monkeypatch.setenv("CHIMERA_BATCH_MODE", "lab")
    return module.SourceFacts()


def live(store, root, names, **options):
    return store.query(root, {"paths": names, **options})


def read(store, root, base, action="pinned", **options):
    return store.query(root, dict(action=action, snapshot_id=base["snapshot_id"], **options))


def test_independent_counts_and_pinned_is_not_live(tmp_path, store, monkeypatch):
    data = {"a.py": b"class X:\n    async def f(self):\n        pass\n",
            "sub/đ.ts": b"export const str = 'xyz';\r\nfunction test() {}\n",
            "bad.py": b"def 7oops():"}
    for name, buf in data.items():
        f = tmp_path / name
        f.parent.mkdir(exist_ok=True)
        f.write_bytes(buf)
    response = live(store, tmp_path, list(data), literals=["def ", "xyz", "xx"], top=1)
    assert response["ok"] and response["disk_checked"] == response["analyzed"] == 3
    actual = response["summary"]
    assert actual["files"] == 3 and actual["bytes"] == sum(map(len, data.values()))
    assert actual["lf"] == 5 and actual["symbols"] == 4 and actual["python_parse_errors"] == 1
    assert actual["literal_counts"] == {"def ": 2, "xyz": 1, "xx": 0}
    expected = hashlib.sha256(b"".join(hashlib.sha256(x).digest() for x in data.values())).hexdigest()
    assert actual["content_sha256"] == expected
    actual["literal_counts"]["def "] = 99
    actual["top"].clear()
    (tmp_path / "a.py").write_text("class Other: pass")
    with monkeypatch.context() as m:
        m.setattr(module, "measure", lambda *_: pytest.fail("snapshot read touched a file"))
        pinned = read(store, tmp_path, response)
        pinned["summary"]["literal_counts"]["xyz"] = 900
        again = read(store, tmp_path, response, top=1)
        assert again["summary"]["literal_counts"]["xyz"] == 1
        assert again["summary"]["literal_counts"]["def "] == 2
        assert again["summary"]["content_sha256"] == expected
        assert again["source"] == "snapshot" and again["disk_checked"] == 0
        assert read(store, tmp_path, response, select=["a.py"])["summary"]["symbols"] == 2
        assert read(store, tmp_path, response, select=["absent.py"])["error"] == "path_not_in_snapshot"
    fresh = read(store, tmp_path, response, "refresh")
    assert fresh["snapshot_revision"] != response["snapshot_revision"]
    assert fresh["summary"]["symbols"] == 3 and fresh["analyzed"] == 1


def test_delta_branches_do_not_certify_untouched_files(tmp_path, store):
    for name in ("a.js", "b.js"):
        (tmp_path / name).write_text("const old = 1")
    base = live(store, tmp_path, ["a.js", "b.js"], literals=["old", "new"])
    for name in ("a.js", "b.js", "added.js"):
        (tmp_path / name).write_text("const new = 1")
    change = read(store, tmp_path, base, "derive", update=["a.js"])
    assert change["summary"]["literal_counts"] == {"old": 1, "new": 1}
    assert change["disk_checked"] == 1 and change["analyzed"] == 1
    assert change["derived"] and change["source"] == "delta"
    assert read(store, tmp_path, change)["derived"]
    parallel = read(store, tmp_path, base, "derive", update=["added.js"], remove=["a.js"])
    assert parallel["changes"]["removed"] == parallel["changes"]["added"] == 1
    assert read(store, tmp_path, base)["summary"]["literal_counts"]["old"] == 2
    complete = read(store, tmp_path, change, "refresh")
    assert complete["changes"]["modified"] == 1
    assert complete["disk_checked"] == 2 and not complete["derived"]
    assert complete["summary"]["literal_counts"] == {"old": 0, "new": 2}
    reordered = read(store, tmp_path, complete, "refresh", paths=["b.js", "a.js"])
    assert reordered["changes"]["order_changed"] and not reordered["analyzed"]
    assert reordered["snapshot_revision"] != complete["snapshot_revision"]
    for invalid in (dict(update=["a.js"], remove=["a.js"]), dict(remove=["new.js"]), {}):
        assert not read(store, tmp_path, base, "derive", **invalid)["ok"]


@pytest.mark.parametrize("fallback", [False, True])
def test_content_not_mtime_or_size_including_native_batch(tmp_path, store, monkeypatch, fallback):
    if fallback:
        monkeypatch.setenv("CHIMERA_NATIVE_XRAY_DISABLE", "1")
    names = [f"m{i}.js" for i in range(23)]
    for name in names:
        (tmp_path / name).write_bytes(b"const aa=1\n")
    base = live(store, tmp_path, names)
    path = tmp_path / names[17]
    old = path.stat()
    path.write_bytes(b"const aa=2\n")
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert path.stat().st_mtime_ns == old.st_mtime_ns
    assert path.stat().st_size == old.st_size
    result = read(store, tmp_path, base, "refresh")
    assert result["ok"] and result["analyzed"] == result["changes"]["modified"] == 1
    assert result["changes"]["examples"] == [names[17]]
    assert result["snapshot_revision"] != base["snapshot_revision"]
    assert result["summary"] == live(store, tmp_path, names)["summary"]


def test_race_during_measurement_is_not_published(tmp_path, store, monkeypatch):
    f = tmp_path / "t.js"
    f.write_bytes(b"const old=1\n")
    base = live(store, tmp_path, ["t.js"])
    old_hash = scan._hash_pass

    def change(plan):
        old = f.stat()
        f.write_bytes(b"const new=1\n")
        os.utime(f, ns=(old.st_atime_ns, old.st_mtime_ns))
        return old_hash(plan)

    monkeypatch.setattr(scan, "_hash_pass", change)
    assert read(store, tmp_path, base, "refresh")["error"] == "inputs_changed"
    assert store.stats()["frames"] == 1
    assert read(store, tmp_path, base)["summary"] == base["summary"]


@pytest.mark.parametrize("names", [
    [], "x.py", [2], ["."], [".."], ["../else.py"], ["sub/../x.py"], [".git/config.py"],
    ["x.py", "x.py"], ["a/b.py", "a\\b.py"], ["x.y"], ["a.py:stream.js"],
    ["x\0y.py"], ["/abs.py"], ["C:/etc/a.py"], ["//host/a.py"], ["sub./x.py"],
    ["name\\./x.py"], ["a//x.py"], [f"{n}.js" for n in range(257)],
])
def test_invalid_manifests_never_enter_scanner(tmp_path, store, names, monkeypatch):
    monkeypatch.setattr(module, "measure", lambda *_: pytest.fail("invalid request reached disk"))
    assert not live(store, tmp_path, names)["ok"]
    assert not store.stats()["frames"]


def test_refuse_links_missing_and_oversize(tmp_path, store, monkeypatch):
    big = tmp_path / "big.py"
    with big.open("wb") as stream:
        stream.truncate(scan.MAX_FILE_BYTES + 1)
    assert live(store, tmp_path, ["big.py"])["error"] == "file_too_large"
    assert not live(store, tmp_path, ["missing.py"])["ok"]
    (tmp_path / "dir.py").mkdir()
    assert not live(store, tmp_path, ["dir.py"])["ok"]
    small = tmp_path / "real.js"
    small.write_bytes(b"abc")
    monkeypatch.setattr(scan, "MAX_TOTAL_BYTES", 2)
    assert live(store, tmp_path, ["real.js"])["error"] == "manifest_too_large"
    monkeypatch.setattr(scan, "MAX_TOTAL_BYTES", 1024)
    try:
        (tmp_path / "link.js").symlink_to(small)
    except OSError:
        # Emulate the NTFS reparse bit on hosts lacking symlink privileges.
        from types import SimpleNamespace
        orig = Path.lstat
        monkeypatch.setattr(Path, "lstat", lambda path: (
            SimpleNamespace(st_mode=orig(small).st_mode, st_file_attributes=0x400)
            if path.name == "link.js" else orig(path)))
    assert live(store, tmp_path, ["link.js"])["error"] == "linked_input"
    assert store.stats()["frames"] == 0


def test_definitions_worker_is_data_only_and_fails_closed(tmp_path, store, monkeypatch):
    f = tmp_path / "app.py"
    f.write_text("def f(): pass\nraise AssertionError('never execute project code')")
    assert live(store, tmp_path, ["app.py"])["summary"]["symbols"] == 1
    monkeypatch.setattr(syntax_worker, "definition_counts",
                        lambda *_: (_ for _ in ()).throw(ValueError("spoof")))
    assert live(store, tmp_path, ["app.py"])["error"] == "source_parser_unavailable"
    assert store.stats()["frames"] == 1


def test_five_simultaneous_branches_and_lru_eviction(tmp_path, store, monkeypatch):
    monkeypatch.setattr(module, "_MAX_ROWS", 30)
    paths = [f"file{i}.js" for i in range(5)]
    for name in paths:
        (tmp_path / name).write_text("old")
    base = live(store, tmp_path, paths, literals=["changed"])
    gate = threading.Barrier(5)

    def branch(name):
        (tmp_path / name).write_text("changed")
        gate.wait(timeout=8)
        result = read(store, tmp_path, base, "derive", update=[name])
        assert result["summary"]["literal_counts"] == {"changed": 1}
        return result

    with ThreadPoolExecutor(5) as pool:
        roots = list(pool.map(branch, paths))
    assert len({r["snapshot_revision"] for r in roots}) == 5
    assert store.stats()["file_rows"] == 30
    for r in roots:
        assert read(store, tmp_path, r)["ok"]
    assert live(store, tmp_path, paths)["ok"]
    assert read(store, tmp_path, base)["error"] == "snapshot_unavailable"
    assert store.stats()["file_rows"] == 30
