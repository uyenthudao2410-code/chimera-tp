"""Cold startup is a checked optimization. It cannot authorize a build or a test."""
from __future__ import annotations

import hashlib
import os
import threading
from types import SimpleNamespace

import pytest

from chimera_tp.omega_spine import dotnet_startup as startup
from chimera_tp.omega_spine.dotnet_compiler import Lease
from chimera_tp.omega_spine.dotnet_graph import InvalidBuild


def digest(data):
    return hashlib.sha256(data).hexdigest()


def client(pid=13, **values):
    run = dict(ok=True, timed_out=False, exit_code=0, pid=pid,
               singleflight_hit=False, caged=dict(job_attached=True, pid=pid))
    run.update(values)
    return run


@pytest.fixture
def context(tmp_path, monkeypatch):
    folder = tmp_path / "release with spaces"
    folder.mkdir()
    sdk = tmp_path / "sdk" / "10.0.102"
    compiler = sdk / "Roslyn/bincore/csc.dll"
    reference = tmp_path / "packs/Microsoft.NETCore.App.Ref/10.0.2/ref/net10.0/System.Runtime.dll"
    for path, token in ((compiler, "COMPILER"), (reference, "REFERENCE")):
        path.parent.mkdir(parents=True)
        path.write_bytes(token.encode())
        monkeypatch.setattr(startup, "_" + token, digest(path.read_bytes()))
    monkeypatch.setattr(startup, "ASSEMBLY", digest(b"pe"))
    env = {"CHIMERA_DOTNET_STARTUP_PROBE": "1"}
    monkeypatch.setattr(startup, "os", SimpleNamespace(name="nt", environ=env))
    monkeypatch.setattr(startup, "_ready", lambda pipe, done: True)
    lease = Lease(pipe="chimera_" + "a" * 32, pid=11)
    return SimpleNamespace(folder=folder, env=env, sdk=sdk, lease=lease, compiler=compiler,
                           reference=reference, info={}, command=["dotnet.exe", "MSBuild.dll"])


def test_another_patch_requires_an_exact_external_pin(context):
    import json

    c = context
    sdk = c.sdk.with_name("10.0.103")
    c.sdk.rename(sdk)
    assert startup._inputs(sdk) is None
    entry = dict(pack="10.0.2", compiler=startup._COMPILER, reference=startup._REFERENCE,
                 assembly=startup.ASSEMBLY)
    for invalid in ("{", "[]", json.dumps({sdk.name: dict(entry, pack="../10.0.2")}),
                    json.dumps({sdk.name: dict(entry, reference="0" * 64)})):
        c.env["CHIMERA_DOTNET_STARTUP_PINS"] = invalid
        assert startup._inputs(sdk) is None
    c.env["CHIMERA_DOTNET_STARTUP_PINS"] = json.dumps({sdk.name: entry})
    inputs = startup._inputs(sdk)
    assert inputs[0] == sdk / "Roslyn/bincore/csc.dll"
    (c.folder / "Startup.cs").write_bytes(startup._SOURCE)
    (c.folder / "Startup.dll").write_bytes(b"pe")
    assert startup._verify(c.folder, inputs, client())["sha256"] == entry["assembly"]
    inputs[0].write_bytes(b"compiler")
    with pytest.raises(InvalidBuild):
        startup._verify(c.folder, inputs, client())


def invoke(c, spawn):
    return startup.build(spawn, c.command, c.sdk, c.folder, c.lease, c.info)


@pytest.mark.parametrize("mode", [
    "other_os", "version", "off", "unknown", "reused", "parked", "no_pid", "other_pipe",
    "missing_compiler", "missing_reference", "changed_compiler", "changed_reference", "not_ready",
])
def test_fallback_uses_original_command_once(context, monkeypatch, mode):
    c = context
    if mode == "other_os":
        monkeypatch.setattr(startup.os, "name", "posix")
    elif mode == "version":
        c.sdk = c.sdk.with_name("10.0.101")
    elif mode in ("off", "unknown"):
        c.env["CHIMERA_DOTNET_STARTUP_PROBE"] = "0" if mode == "off" else "yes"
    elif mode == "reused":
        c.lease.reused = True
    elif mode == "parked":
        c.lease.previous = object()
    elif mode == "other_pipe":
        c.lease.pipe += "a"
    elif mode == "no_pid":
        c.lease.pid = 0
    elif mode == "not_ready":
        monkeypatch.setattr(startup, "_ready", lambda pipe, done: False)
    else:
        action, key = mode.split("_")
        path = getattr(c, key)
        if action == "missing":
            path.rename(path.with_suffix(".old"))
        else:
            path.write_bytes(path.read_bytes().lower())
    calls = []

    def spawn(command):
        calls.append(command)
        return client(12)

    assert invoke(c, spawn) == client(12)
    assert calls == [c.command] and c.info == {} and not list(c.folder.iterdir())


@pytest.mark.parametrize("mode", ["pass", "fail", "timeout", "throws", "probe_timeout", "duplicate_pid"])
def test_overlaps_but_joins_even_if_the_real_build_fails(context, mode):
    c = context
    project = client(12)
    if mode in ("fail", "timeout"):
        project.update(ok=False, timed_out=mode == "timeout", exit_code=1)
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    calls = []

    def spawn(command, *, cwd=None):
        calls.append(command)
        if cwd is None:
            assert command is c.command and started.wait(3)
            release.set()
            if mode == "throws":
                raise OSError("project")
            return project
        assert cwd == c.folder / "startup"
        assert command[:2] == ["dotnet.exe", str(c.compiler)]
        assert "/shared:" + c.lease.pipe in command and "/reference:" + str(c.reference) in command
        assert command[-1] == "Startup.cs" and (cwd / command[-1]).read_bytes() == startup._SOURCE
        assert "/deterministic+" in command and "/noconfig" in command
        started.set()
        assert release.wait(3)
        try:
            if mode == "probe_timeout":
                return client(ok=False, timed_out=True, exit_code=-1)
            (cwd / "Startup.dll").write_bytes(b"pe")
            return client(12 if mode == "duplicate_pid" else 13)
        finally:
            finished.set()

    if mode == "throws":
        with pytest.raises(OSError, match="project"):
            invoke(c, spawn)
    elif mode == "duplicate_pid":
        with pytest.raises(InvalidBuild, match="duplicate"):
            invoke(c, spawn)
    else:
        result = invoke(c, spawn)
        if mode == "probe_timeout":
            assert result["timed_out"] and not result["ok"]
        else:
            assert result is project
    assert finished.is_set() and len(calls) == 2
    assert c.info == ({"startup_probe": {"pid": 13, "sha256": digest(b"pe")}} if mode == "pass" else {})
    assert c.lease.verified_build is None and c.lease.declarations is None


@pytest.mark.parametrize("change", [
    "source", "assembly", "reference", "compiler", "hardlink_source", "hardlink_assembly", "missing",
    "job", "pid", "bool_pid", "cached", "failed", "bad_exit", "bool_exit", "timeout",
])
def test_damaged_probe_never_authorizes_reuse(context, change):
    c = context
    source = c.folder / "Startup.cs"
    assembly = c.folder / "Startup.dll"
    source.write_bytes(startup._SOURCE)
    assembly.write_bytes(b"pe")
    files = dict(source=source, assembly=assembly, compiler=c.compiler, reference=c.reference)
    run = client()
    inputs = startup._inputs(c.sdk)
    assert startup._verify(c.folder, inputs, run)["pid"] == 13
    if change in files:
        path = files[change]
        stamp = path.stat()
        data = path.read_bytes()
        path.write_bytes(bytes([data[0] ^ 1]) + data[1:])
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    elif change.startswith("hardlink_"):
        os.link(files[change.split("_")[1]], c.folder / "alias")
    elif change == "missing":
        assembly.rename(assembly.with_suffix(".old"))
    elif change == "job":
        run["caged"]["job_attached"] = False
    elif change == "pid":
        run["pid"] += 1
    elif change == "bool_pid":
        run = client(True)
    else:
        run.update(dict(cached={"singleflight_hit": True}, failed={"ok": False},
                        bad_exit={"exit_code": 1}, bool_exit={"exit_code": False},
                        timeout={"timed_out": True})[change])
    with pytest.raises((InvalidBuild, OSError)):
        startup._verify(c.folder, inputs, run)


def test_real_private_pipe_wait_ends_with_project(monkeypatch):
    import ctypes

    waited = []

    class Wait:
        def __call__(self, name, ms):
            waited.append((name, ms))
            done.set()
            return False

    done = threading.Event()
    pipe = "chimera_" + "0" * 32
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: SimpleNamespace(WaitNamedPipeW=Wait()),
                        raising=False)
    assert not startup._ready(pipe, done)
    assert waited == [("\\\\.\\pipe\\" + pipe, 5)]
