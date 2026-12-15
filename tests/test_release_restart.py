"""A scheduled boot is allowed to change a PID, never the last deployment record."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import chimera_release_watcher as watcher


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, record):
    path.write_text(json.dumps(record, sort_keys=True), encoding="utf8")


def snapshot(root):
    return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def boot(tmp_path, monkeypatch):
    root = tmp_path / "releases"
    target = root / "same"
    pkg = target / "chimera_tp"
    pkg.mkdir(parents=True)
    source = pkg / "__init__.py"
    source.write_bytes(b"output = 1\n")
    native = pkg / "_chimera_core.dll"
    native.write_bytes(b"native")
    tree = digest(f"__init__.py:{digest(source.read_bytes())}\n".encode())
    desired = dict(schema="chimera.desired_release.v1", epoch="same", rollback_epoch="prev",
                   requested_at=120.0, tree_sha256=tree, py_files=1, health_endpoints=[
                       "/.well-known/chimera.json", "/mcp", "/remote", "/remote/rtc/status"])
    manifest = dict(schema="chimera.release.manifest.v1", epoch="same", tree_sha256=tree,
                    py_files=1, staged_at=100.0,
                    binary_sha256={"chimera_tp/_chimera_core.dll": digest(native.read_bytes())})
    manifest_path = target / "RELEASE_MANIFEST.json"
    write(manifest_path, manifest)
    live = dict(runtime_source_dir=str(target), pid=45, same_session=True,
                caller_session_id=1, daemon_session_id=1, mcp_tools=6, rss_mib=40.0,
                mcp_tools_ok=True, rss_ok=True, epoch_ok=True, beacon_ok=True)
    task_name = "ChimeraHyperDashboard"
    prior = dict(ok=True, rolled_back=False, epoch="same", rollback_epoch="prev", tree_sha256=tree,
                 converged_at=130.0, live={**live, "pid": 30}, rollback_apply=None,
                 manifest_sha256=digest(manifest_path.read_bytes()),
                 apply=dict(ok=True, platform="windows_schtask", port=9780, task_name=task_name,
                            rel_dir=str(target)))
    desired_path = root / "DESIRED_RELEASE.json"
    receipt_path = root / "RELEASE_RECEIPT.json"
    write(desired_path, desired)
    write(receipt_path, prior)
    task = dict(ok=True, clean=True, state="Running", task_name=task_name, working_directory=str(target),
                action_count=1, engine_pids=[45], last_run_ms=203000, execute=str(tmp_path / "pythonw.exe"),
                arguments="-m chimera_tp daemon", interactive_logon=True, unlimited_execution_time=True)
    obs = dict(boot=200.0, birth=203.2, cwd=str(target), exe=task["execute"],
               argv=["-m", "chimera_tp", "daemon"], listeners=[45])
    from scripts import chimera_restart_proof as proof

    monkeypatch.setattr(watcher, "_is_windows", lambda: True)
    monkeypatch.setattr(watcher, "_load_sibling_script", lambda name: proof)
    monkeypatch.setattr(watcher, "audit_soak_task", lambda **kw: {"ok": True, "present": False})
    monkeypatch.setattr(watcher, "_windows_session_parity", lambda pid: {"same_session": True})
    monkeypatch.setattr(watcher, "audit_windows_schtask", lambda **kw: dict(task))
    monkeypatch.setattr(watcher, "audit_linux_systemd_dropins",
                        lambda *a, **kw: {"compact_index_cache_configured": True})
    monkeypatch.setattr(watcher, "_probe_health_once", lambda *a, **kw: (True, dict(live)))
    monkeypatch.setattr(watcher, "_probe_health", lambda *a, **kw: (True, dict(live)))
    monkeypatch.setattr(proof, "_clock", lambda pid: (obs["boot"], obs["birth"]))
    monkeypatch.setattr(proof, "_process", lambda pid, port: dict(obs))
    monkeypatch.setattr(proof, "_check_remote", lambda *a, **kw: None)
    return SimpleNamespace(**locals())


def status(case):
    before = snapshot(case.root)
    result = watcher.audit_preflight(case.root)
    assert before == snapshot(case.root)
    return result


@pytest.mark.parametrize("reused", [False, True])
def test_proven_boot_keeps_rollout_immutable(boot, reused):
    if reused:
        boot.prior["live"]["pid"] = boot.live["pid"]
        write(boot.receipt_path, boot.prior)
    before = snapshot(boot.root)
    result = status(boot)
    assert result["clean"], result
    receipt = result["receipt"]
    assert receipt["state"] == "verified_restart"
    assert receipt["pid"] == boot.prior["live"]["pid"]
    assert receipt["restart"]["pid"] == 45
    assert receipt["restart"]["birth"] == 203.2
    assert receipt["restart"]["boot"] == 200.0
    assert receipt["restart"]["py_files"] == 1
    assert receipt["restart"]["binary_count"] == 1
    for dry in (True, False):
        actual = watcher.converge(boot.root, dry_run=dry)
        assert actual["action"] == "already_converged"
        assert actual["receipt"] == receipt
        assert snapshot(boot.root) == before


@pytest.mark.parametrize(("section", "key", "value"), [
    ("prior", "ok", False), ("prior", "rolled_back", True), ("prior", "epoch", "other"),
    ("prior", "rollback_epoch", "old"), ("prior", "converged_at", 201.0),
    ("prior", "converged_at", True), ("prior", "converged_at", 119.99),
    ("prior", "tree_sha256", "f" * 64), ("prior", "manifest_sha256", "c" * 64),
    ("prior", "apply", {}), ("prior", "rollback_apply", {"ok": True}),
    ("desired", "py_files", 2), ("desired", "py_files", True), ("desired", "requested_at", 99.0),
    ("desired", "health_endpoints", ["/mcp"]), ("desired", "tree_sha256", "a" * 64),
    ("manifest", "py_files", 2), ("manifest", "epoch", "sam"),
    ("manifest", "tree_sha256", "d" * 64), ("manifest", "binary_sha256", {}),
    ("manifest", "binary_sha256", {"../unrelated": "d" * 64}),
    ("task", "state", "Ready"), ("task", "engine_pids", [44]), ("task", "engine_pids", [45, 45]),
    ("task", "last_run_ms", 198000), ("task", "action_count", 2), ("task", "working_directory", "other"),
    ("task", "arguments", "-m something_else daemon"), ("task", "execute", "python.exe"),
    ("task", "clean", False), ("task", "task_name", "wrong"),
    ("obs", "listeners", [46]), ("obs", "listeners", [45, 46]), ("obs", "cwd", "other"),
    ("obs", "exe", "unrelated.exe"), ("obs", "argv", ["unrelated"]), ("obs", "birth", 199.0),
    ("obs", "birth", float("nan")), ("obs", "boot", float("inf")), ("obs", "boot", 110.0),
    ("live", "same_session", False), ("live", "pid", True), ("live", "beacon_ok", False),
    ("live", "mcp_tools", 5), ("live", "rss_mib", 80.0), ("live", "runtime_source_dir", "other"),
])
def test_never_guess_a_restart(boot, section, key, value):
    record = getattr(boot, section)
    record[key] = value
    if section in {"prior", "manifest", "desired"}:
        write(boot.receipt_path if section == "prior" else getattr(boot, section + "_path"), record)
    if section == "manifest":
        boot.prior["manifest_sha256"] = digest(boot.manifest_path.read_bytes())
        write(boot.receipt_path, boot.prior)
    assert not status(boot)["clean"]


@pytest.mark.parametrize("target", ["source", "native", "extra", "new_module", "no_manifest", "duplicate"])
def test_invalid_on_disk_tree_never_rebinds(boot, target):
    if target in ("source", "native"):
        path: Path = getattr(boot, target)
        original = path.read_bytes()
        path.write_bytes(original[:-1] + b"!")
    elif target == "extra":
        (boot.pkg / "extra.pyd").write_bytes(b"unexpected")
    elif target == "new_module":
        (boot.pkg / "extra.py").write_bytes(b"")
    elif target == "duplicate":
        boot.manifest_path.write_text('{"epoch":"same","epoch":"same"}', encoding="utf8")
    else:
        boot.manifest_path.rename(boot.target / "missing")
    assert not status(boot)["clean"]


@pytest.mark.parametrize("target", ["source", "native", "receipt", "desired", "task", "pid", "timeout"])
def test_race_while_probing_is_rejected(boot, monkeypatch, target):
    def change(*args, **kwargs):
        if target == "timeout":
            raise TimeoutError("endpoint")
        if target in ("source", "native"):
            getattr(boot, target).write_bytes(b"other")
        elif target == "task":
            boot.task["engine_pids"] = [46]
        elif target == "pid":
            boot.obs["birth"] += 0.5
        else:
            getattr(boot, target + "_path").write_bytes(b"{}")
    monkeypatch.setattr(boot.proof, "_check_remote", change)
    assert not watcher.audit_preflight(boot.root)["clean"]


def test_same_boot_pid_reuse_is_not_a_restart(boot):
    boot.prior["live"]["pid"] = boot.live["pid"]
    write(boot.receipt_path, boot.prior)
    boot.obs["boot"] = 101
    assert not status(boot)["clean"]
    boot.obs["birth"] = 125
    assert status(boot)["receipt"]["state"] == "current"
