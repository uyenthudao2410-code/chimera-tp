"""Overlap private Roslyn startup with SDK evaluation on a verified installation.

A small deterministic compilation checks that this toolchain still produces
the measured PE. It has no project inputs, never runs the output, and supplies
neither a build receipt nor a test result. Every project still goes through
the ordinary MSBuild, reference, product and test checks.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import threading
import time

from .dotnet_graph import FileHashes, InvalidBuild, require

# Derived from the SDK 10.0.102 / Microsoft.NETCore.App.Ref 10.0.2 fixture.
# Other versions need independently measured pins from the process owner.
_SOURCE = b"internal sealed class Startup { internal int Convert(int salt) => salt + 5; }\n"
_REFERENCE = "16dc42f61cdf05492ed57a9bdef2b702e7f8f5b581f3fcff665990a977822566"
_COMPILER = "6aaa1cedd6bac4aca609b0f84a438b5c7e262bf4539824a4a937700ba337a07e"
ASSEMBLY = "059ccda44b272f5cf0419df29242e00bfe57c73b6617de75aa139d44cda2f52e"


def _pins(version):
    """Never infer trust from the files being checked or from a repository file."""
    if version == "10.0.102":
        return "10.0.2", _COMPILER, _REFERENCE, ASSEMBLY
    raw = os.environ.get("CHIMERA_DOTNET_STARTUP_PINS", "")
    if not raw or len(raw) > 4096 or not re.fullmatch(r"10\.0\.[0-9]{3}", version):
        return None
    import json

    try:
        entry = json.loads(raw)[version]
        pack = entry["pack"]
        digests = tuple(entry[k] for k in ("compiler", "reference", "assembly"))
        if (re.fullmatch(r"10\.0\.[0-9]{1,4}", pack)
                and all(re.fullmatch(r"[a-f0-9]{64}", h) for h in digests)):
            return pack, *digests
    except (KeyError, TypeError, ValueError, RecursionError):
        pass
    return None


def _inputs(sdk: Path):
    pins = _pins(sdk.name)
    if pins is None:
        return None
    pack, compiler_sha, reference_sha, assembly_sha = pins
    compiler = sdk / "Roslyn" / "bincore" / "csc.dll"
    reference = sdk.parents[1] / "packs/Microsoft.NETCore.App.Ref" / pack / "ref/net10.0/System.Runtime.dll"
    hashes = FileHashes()
    if hashes(compiler) == compiler_sha and hashes(reference) == reference_sha:
        return compiler, reference, compiler_sha, reference_sha, assembly_sha
    return None


def _ready(pipe, done):
    """Don't let a /shared client start its own server before ours is ready."""
    import ctypes
    from ctypes import wintypes

    wait = ctypes.WinDLL("kernel32", use_last_error=True).WaitNamedPipeW
    wait.argtypes = (wintypes.LPCWSTR, wintypes.DWORD)
    wait.restype = wintypes.BOOL
    deadline = time.monotonic() + .75
    while not done.is_set() and time.monotonic() < deadline:
        if wait("\\\\.\\pipe\\" + pipe, 5):
            return not done.is_set()
        done.wait(.004)
    return False


def _verify(folder, inputs, run):
    import hashlib

    require(run.get("ok") is True and run.get("timed_out") is False
            and type(run.get("exit_code")) is int and run["exit_code"] == 0 and
            run.get("singleflight_hit") is False and (run.get("caged") or {}).get("job_attached") is True,
            "startup compiler did not return a fresh, caged result")
    pid = run.get("pid")
    require(type(pid) is int and pid > 0 and pid == run["caged"].get("pid"), "startup compiler identity")
    compiler, reference, compiler_sha, reference_sha, assembly_sha = inputs
    source, assembly = folder / "Startup.cs", folder / "Startup.dll"
    hashes = FileHashes()
    require(hashes(compiler) == compiler_sha and hashes(reference) == reference_sha, "startup inputs changed")
    require(all(path.stat().st_nlink == 1 for path in (source, assembly)), "linked startup artifact")
    require(hashes(source) == hashlib.sha256(_SOURCE).hexdigest(), "startup source changed")
    require(hashes(assembly) == assembly_sha, "unexpected startup assembly")
    return {"pid": pid, "sha256": assembly_sha}


def build(spawn, command, sdk, folder, lease, info):
    """Start at most one check. Join it even if MSBuild throws or times out."""
    if (os.name != "nt" or os.environ.get("CHIMERA_DOTNET_STARTUP_PROBE", "1") != "1"
            or lease.reused or lease.previous is not None
            or type(lease.pid) is not int or lease.pid <= 0
            or not re.fullmatch(r"chimera_[0-9a-f]{32}", lease.pipe)):
        return spawn(command)
    try:
        inputs = _inputs(sdk)
    except (InvalidBuild, OSError):
        inputs = None
    if inputs is None:
        return spawn(command)

    done = threading.Event()
    scratch = folder / "startup"

    def check():
        if not _ready(lease.pipe, done):
            return None
        compiler, reference = inputs[:2]
        scratch.mkdir()
        with (scratch / "Startup.cs").open("xb") as stream:
            stream.write(_SOURCE)
        args = [command[0], str(compiler), "/noconfig", "/shared:" + lease.pipe,
                "/nostdlib+", "/nologo", "/t:library", "/out:Startup.dll",
                "/deterministic+", "/reference:" + str(reference), "Startup.cs"]
        # spawn derives both timeouts from the same absolute call deadline.
        return spawn(args, cwd=scratch)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="roslyn-start") as pool:
        future = pool.submit(check)
        try:
            result = spawn(command)
        finally:
            done.set()
        if not result.get("ok") or result.get("timed_out") or result.get("exit_code") != 0:
            return result
        run = future.result()
        if run is not None:
            if run.get("timed_out"):
                return run
            receipt = _verify(scratch, inputs, run)
            require(receipt["pid"] not in (lease.pid, result.get("pid")), "duplicate startup process")
            info["startup_probe"] = receipt
        return result
