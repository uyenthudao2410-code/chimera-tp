"""Transaction for the content-verified SDK build path and one fresh VSTest run."""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from ..platform.agent_workspace import LeaseBusy, file_lock
from . import dotnet_artifacts as artifacts
from . import dotnet_graph as graph_api
from .dotnet_trx import EvidenceError, read_suites

_TARGETS = Path(__file__).with_name("dotnet_receipt.targets")


class VerificationError(Exception):
    def __init__(self, error, stage, detail=""):
        self.error = error
        self.stage = stage
        super().__init__(detail or error)


def _acquire(stack, repo):
    # One cross-process lease per checkout, including the full-build fallback.
    # A collision on a lock stripe can only cause a retry, never shared outputs.
    key = hashlib.sha256(os.fsencode(os.path.normcase(str(repo.resolve())))).hexdigest()
    lock = Path(tempfile.gettempdir()) / ("chimera-dotnet-" + key[:3] + ".lock")
    try:
        stack.enter_context(file_lock(lock))
    except LeaseBusy as exc:
        raise VerificationError("build_busy", "build") from exc


def _elapsed(started):
    return round((time.perf_counter() - started) * 1000, 3)


def _command(exe, sdk, folder, lease, rebuild):
    flags = ["-p:UseSharedCompilation=false"]
    if lease.pipe:
        flags = ["-p:UseSharedCompilation=true", "-p:SharedCompilationId=" + lease.pipe]
    return [exe, str(sdk / "MSBuild.dll"), str(folder / "Selected.slnx"),
            "-nologo", "-v:q", "-nodeReuse:false",
            "-m:1", "-target:Rebuild" if rebuild else "-target:Build", "-p:SkipCompilerExecution=false",
            "-p:ProvideCommandLineArgs=true",
            "-p:ChimeraProof=" + str(folder), "-p:CustomAfterMicrosoftCommonTargets=" + str(_TARGETS),
            *flags]


def _build(spawn, exe, sdk, graph, lease, info, stable=None):
    previous = lease.previous
    rebuild = previous is not None and not previous.unchanged(graph)
    if rebuild:
        previous = None
        info["recovery"] = "artifacts_changed"
    dirty = graph.dirty(previous.inputs if previous else None)
    if not dirty and previous is not None:
        # Reuse verified products only. VSTest still runs below.
        return previous, set(), dirty
    if (previous is not None and len(dirty) == 1 and stable is not None
            and os.environ.get("CHIMERA_DOTNET_REPLAY") != "0"):
        from .dotnet_replay import replay

        try:
            proof = replay(spawn, exe, sdk, graph, lease, next(iter(dirty)), stable, info)
        except (OSError, graph_api.InvalidBuild) as exc:
            raise VerificationError("unverified_build", "build", str(exc)) from exc
        if proof is not None:
            return proof, dirty, dirty
    for attempt in range(2):
        with tempfile.TemporaryDirectory(prefix="chimera-build-") as path:
            folder = Path(path)
            artifacts.prepare(graph, folder, dirty)
            run = spawn(_command(exe, sdk, folder, lease, rebuild))
            if run.get("timed_out"):
                raise VerificationError("timeout", "build")
            if not run.get("ok") or run.get("exit_code") != 0:
                raise VerificationError("build_failed", "build",
                                        str(run.get("stdout", "")) + str(run.get("stderr", "")))
            try:
                proof, compiled = artifacts.collect(graph, folder, dirty, previous, sdk.name)
                return proof, compiled, dirty
            except (OSError, graph_api.InvalidBuild) as exc:
                # An inconsistent incremental copy or reference may be fixed by
                # one clean SDK rebuild. A test failure is never retried.
                if rebuild or attempt:
                    raise VerificationError("unverified_build", "build", str(exc)) from exc
                rebuild = True
                info["recovery"] = "inconsistent_build"
                previous, dirty = None, set(graph.projects)


@dataclass
class Batch:
    suites: dict
    graph: graph_api.Graph
    products: artifacts.Proof
    lease: object
    exe: str
    compiler: Path
    configuration: str

    def publish(self, env):
        """Publish only after the entire transaction rechecks the input snapshot."""
        try:
            if (self.products.unchanged(self.graph)
                    and self.configuration == graph_api.configuration(self.graph, self.exe, self.compiler, env)):
                if all(row["error"] != "no_tests_run" for row in self.suites.values()):
                    self.lease.verified_build = self.products
                return True
        except (OSError, ValueError, RuntimeError):
            pass
        return False


def _names(items):
    return [name[:80] for name in sorted(items)[:16]]


def _probe_sdk(spawn, exe):
    check = spawn([exe, "--version"])
    if check.get("timed_out"):
        raise VerificationError("timeout", "sdk")
    if not check.get("ok") or check.get("exit_code") != 0:
        raise graph_api.Unsupported("SDK selection failed")
    return check.get("stdout", "").strip()


def _warm_sdk(session, graph, exe, env):
    """Reuse only the selection proven by a completed verification."""
    previous = session.verified_key()
    if previous is None:
        return None
    hint = graph_api.single_sdk(graph.repo, exe)
    if hint is None:
        return None
    try:
        compiler = graph_api.toolchain(exe, hint[0])
        key = graph_api.configuration(graph, exe, compiler, env)
        if key == previous and graph_api.single_sdk(graph.repo, exe) == hint:
            return compiler, key
    except (OSError, ValueError, RuntimeError):
        # A missing restore or changed SDK must go through the cold checks.
        pass
    return None


def run(stack, cage, spawn, repo, exe, tests, manifest, env, stable, result):
    """Return None only before starting an unsupported plan. Never hide failures."""
    _acquire(stack, repo)
    if (sys.platform != "win32" or os.environ.get("CHIMERA_DOTNET_INCREMENTAL") == "0"
            or not _TARGETS.is_file()):
        return None
    started = time.perf_counter()
    try:
        graph = graph_api.discover(repo, tests, manifest)
        session = cage.dotnet_session()
        warm = _warm_sdk(session, graph, exe, env)
        if warm is None:
            compiler = graph_api.toolchain(exe, _probe_sdk(spawn, exe))
            key = None
        else:
            compiler, key = warm
        sdk = compiler.parents[2]
        version = sdk.name
    except graph_api.Unsupported:
        return None

    result["build_mode"] = "content_graph"
    info = result["build"] = dict(sdk=version, sdk_source="cli", projects=len(graph.projects))
    try:
        try:
            if key is None:
                key = graph_api.configuration(graph, exe, compiler, env)
        except graph_api.RestoreRequired as exc:
            raise VerificationError("restore_required", "restore", str(exc)) from exc
        lease = stack.enter_context(session.borrow(key, compiler))
        if warm is not None:
            if lease.reused:
                info["sdk_source"] = "verified_layout"
            else:
                # Idle expiry or a concurrent borrower can invalidate the hint.
                try:
                    if _probe_sdk(spawn, exe) != version:
                        raise VerificationError("inputs_changed", "sdk")
                except graph_api.Unsupported as exc:
                    raise VerificationError("inputs_changed", "sdk") from exc
        info.update(compiler_pid=lease.pid, compiler_reused=lease.reused)

        def current():
            return stable() and key == graph_api.configuration(graph, exe, compiler, env)

        proof, compiled, dirty = _build(spawn, exe, sdk, graph, lease, info, current)
    finally:
        info["build_ms"] = _elapsed(started)
    info.update(forced=_names(dirty), compiled=_names(compiled), compiled_count=len(compiled),
                reused_count=len(graph.projects) - len(compiled), artifacts_sha256=proof.stamp)
    try:
        if not stable() or key != graph_api.configuration(graph, exe, compiler, env):
            raise VerificationError("inputs_changed", "build")
    except (OSError, graph_api.RestoreRequired, graph_api.InvalidBuild) as exc:
        raise VerificationError("inputs_changed", "build") from exc
    assemblies = proof.assemblies(graph)
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="chimera-trx-") as directory:
        run = spawn([exe, str(sdk / "vstest.console.dll"), *map(str, assemblies.values()), "--Parallel",
                     "--logger:trx", "--ResultsDirectory:" + directory])
        info["test_ms"] = _elapsed(started)
        result["stdout"] = str(run.get("stdout") or "")[-4000:]
        result["stderr"] = str(run.get("stderr") or "")[-2000:]
        if run.get("timed_out"):
            raise VerificationError("timeout", "test")
        try:
            rc = run.get("exit_code")
            if bool(run.get("ok")) != (rc == 0):
                raise EvidenceError("inconsistent VSTest status")
            suites = read_suites(Path(directory), assemblies, rc, run.get("stdout") or "")
        except EvidenceError as exc:
            raise VerificationError("no_tests_run" if run.get("ok") else "tests_failed",
                                    "test_evidence", str(exc)) from exc
    return Batch(suites, graph, proof, lease, exe, compiler, key)
