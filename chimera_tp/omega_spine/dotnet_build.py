"""Transaction for the content-verified SDK build path and one fresh VSTest run."""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import time
from dataclasses import dataclass, replace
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


def _joined(proof, graph, check, *args):
    """Hash two disjoint input sets concurrently, scoped to one checkpoint."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="sdk-hash") as pool:
        future = pool.submit(check, *args)
        unchanged = proof.unchanged(graph)
        return unchanged, future.result()


def _build(spawn, exe, sdk, graph, lease, info, stable=None, *, checked=None):
    previous = lease.previous
    rebuild = previous is not None and previous is not checked and not previous.unchanged(graph)
    if rebuild:
        previous = None
        info["recovery"] = "artifacts_changed"
    dirty = graph.dirty(previous.inputs if previous else None)
    if getattr(lease, "test_only", False) and (dirty or previous is None):
        raise VerificationError("inputs_changed", "build", "test-only lease is no longer valid")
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
            indexed = False
            if previous is None and not attempt and not rebuild and lease.pipe:
                from . import dotnet_facts

                indexed = dotnet_facts.prepare(sdk, graph, folder)
            command = _command(exe, sdk, folder, lease, rebuild)
            # Startup has its own measured compiler/pack/PE allowlist. A pin
            # for another patch must not enable the SDK-specific fact adapter.
            pinned_startup = (previous is None and not attempt and not rebuild and lease.pipe
                              and os.getenv("CHIMERA_DOTNET_STARTUP_PINS")
                              and graph.framework == "net10.0")
            if (indexed or pinned_startup) and not lease.reused:
                from . import dotnet_startup

                try:
                    run = dotnet_startup.build(spawn, command, sdk, folder, lease, info)
                except (OSError, graph_api.InvalidBuild) as exc:
                    raise VerificationError("unverified_build", "build", str(exc)) from exc
            else:
                run = spawn(command)
            if run.get("timed_out"):
                raise VerificationError("timeout", "build")
            if not run.get("ok") or run.get("exit_code") != 0:
                raise VerificationError("build_failed", "build",
                                        str(run.get("stdout", "")) + str(run.get("stderr", "")))
            try:
                proof, compiled = artifacts.collect(graph, folder, dirty, previous, sdk.name)
                if indexed:
                    try:
                        lease.declarations = dotnet_facts.collect(folder, sdk, graph, proof)
                    except (OSError, ValueError, RuntimeError) as exc:
                        raise VerificationError("unverified_build", "build", str(exc)) from exc
                    info["fact_index"] = "verified" if lease.declarations else "unsupported"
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
    configuration: graph_api.BuildIdentity
    adapter: object = None

    def publish(self, env):
        """Publish only after the entire transaction rechecks the input snapshot."""
        try:
            if self.adapter is not None and not self.adapter.current():
                return False
            unchanged, current = _joined(self.products, self.graph, graph_api.configuration,
                                         self.graph, self.exe, self.compiler, env)
            if unchanged and self.configuration == current:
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


def _warm_scope(session, requested, manifest, exe, env, state=None):
    """Keep an attested superset for publication, never for test selection.

    A narrower edit can reuse its predecessor's dependency fan-out. Reject
    the hint if an unrequested project, its restore or any product changed.
    No additional checkout is touched and no test result is retained.
    """
    if os.environ.get("CHIMERA_DOTNET_SCOPE") == "0":
        return None
    key, proof = state if state is not None else session.verified_state()
    if (not isinstance(key, graph_api.BuildIdentity) or proof is None
            or (key.workspace and key.workspace != str(requested.repo))
            or not set(requested.tests) < set(key.tests)):
        return None
    try:
        wide = graph_api.discover(requested.repo, key.tests, manifest)
        if wide.dirty(proof.inputs).difference(requested.projects):
            return None
        valid, warm = _joined(proof, wide, _warm_sdk, session, wide, exe, env)
        if valid and warm and warm[1] == key:
            return wide, warm
    except (OSError, ValueError, RuntimeError):
        pass
    return None


@dataclass(frozen=True)
class _RetiredScope:
    graph: graph_api.Graph
    key: graph_api.BuildIdentity
    ticket: object
    proof: artifacts.Proof
    test_only: bool
    repair: artifacts.CopyRepair | None = None


def _precheck_parked(ticket, requested, manifest):
    """Restore and hash a parked receipt while dotnet --version runs."""
    key = ticket.key
    wider = requested.tests != key.tests
    if wider and (os.environ.get("CHIMERA_DOTNET_RETIRED_SCOPE") == "0"
                  or os.environ.get("CHIMERA_DOTNET_SCOPE") == "0"
                  or not set(requested.tests) < set(key.tests)):
        return None
    try:
        proof = ticket.restore(key)
        if proof is None:
            return None
        graph = graph_api.discover(requested.repo, key.tests, manifest) if wider else requested
        dirty = graph.dirty(proof.inputs)
        if wider and dirty.difference(requested.projects):
            return None
        if not wider and not dirty and os.environ.get("CHIMERA_DOTNET_RETIRED_SCOPE") == "0":
            return None
        valid = proof.unchanged(graph)
        return graph, proof, dirty, wider, valid
    except (OSError, ValueError, RuntimeError):
        return None


def _retired_scope(session, requested, manifest, exe, compiler, env):
    """Validate an idle superset or a test-only run after a fresh CLI probe.

    An exact graph with real edits already has a cold-compiler replay path.
    Discard this hint if a wider graph would build an unrelated project.
    """
    if os.environ.get("CHIMERA_DOTNET_RETIRED_SCOPE") == "0":
        return None
    ticket = session.parked_hint(requested.repo)
    if ticket is None:
        return None
    key = ticket.key
    wider = requested.tests != key.tests
    if wider and (os.environ.get("CHIMERA_DOTNET_SCOPE") == "0"
                  or not set(requested.tests) < set(key.tests)):
        return None
    try:
        proof = ticket.restore(key)
        if proof is None:
            return None
        graph = graph_api.discover(requested.repo, key.tests, manifest) if wider else requested
        dirty = graph.dirty(proof.inputs)
        if dirty and (not wider or dirty.difference(requested.projects)):
            return None
        valid, current = _joined(proof, graph, graph_api.configuration, graph, exe, compiler, env)
        if valid and current == key:
            return _RetiredScope(graph, key, ticket, proof, not dirty)
        if not valid and not dirty and not wider and current == key:
            # Only plan here. The session must still own this exact ticket
            # under the build lease when the file is actually replaced.
            repair = artifacts.plan_copy_repair(graph, proof)
            if repair is not None:
                return _RetiredScope(graph, key, ticket, proof, True, repair)
    except (OSError, ValueError, RuntimeError):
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
        requested = graph_api.discover(repo, tests, manifest)
        session = cage.dotnet_session()
        state = session.verified_state()
        hint = _warm_scope(session, requested, manifest, exe, env, state)
        old, checked = state
        if hint:
            graph, warm = hint
        else:
            graph = requested
            if (isinstance(old, graph_api.BuildIdentity) and old.workspace == str(repo)
                    and old.tests == graph.tests and checked is not None):
                valid, warm = _joined(checked, graph, _warm_sdk, session, graph, exe, env)
                if not valid:
                    checked = None
            else:
                checked = None
                warm = _warm_sdk(session, graph, exe, env)
        retired = None
        prechecked = None
        if warm is None:
            ticket = session.parked_hint(requested.repo)
            pre = None
            if ticket is not None and os.environ.get("CHIMERA_DOTNET_RESUME") != "0":
                from concurrent.futures import ThreadPoolExecutor

                with ThreadPoolExecutor(max_workers=1, thread_name_prefix="sdk-probe") as pool:
                    sdk_future = pool.submit(_probe_sdk, spawn, exe)
                    pre = _precheck_parked(ticket, requested, manifest)
                    sdk_version = sdk_future.result()
                compiler = graph_api.toolchain(exe, sdk_version)
            else:
                compiler = graph_api.toolchain(exe, _probe_sdk(spawn, exe))
            key = None
            if pre is not None:
                cand_graph, cand_proof, cand_dirty, cand_wider, cand_valid = pre
                try:
                    current_key = graph_api.configuration(cand_graph, exe, compiler, env)
                except (OSError, ValueError, RuntimeError):
                    current_key = None
                if current_key == ticket.key:
                    if (not cand_dirty or cand_wider) and os.environ.get("CHIMERA_DOTNET_RETIRED_SCOPE") != "0":
                        if cand_valid:
                            retired = _RetiredScope(cand_graph, ticket.key, ticket, cand_proof, not cand_dirty)
                        elif not cand_dirty and not cand_wider:
                            repair = artifacts.plan_copy_repair(cand_graph, cand_proof)
                            if repair is not None:
                                retired = _RetiredScope(cand_graph, ticket.key, ticket, cand_proof, True, repair)
                    elif not cand_wider and cand_dirty and cand_valid:
                        key = current_key
                        prechecked = cand_proof
                elif not cand_wider and current_key is not None:
                    key = current_key
            if retired is not None:
                graph, key = retired.graph, retired.key
        else:
            compiler, key = warm
        sdk = compiler.parents[2]
        version = sdk.name
    except graph_api.Unsupported:
        return None

    result["build_mode"] = "content_graph"
    info = result["build"] = dict(sdk=version, sdk_source="cli", projects=len(graph.projects),
                                  requested_projects=len(requested.projects), selected_suites=len(tests),
                                  build_suites=len(graph.tests), scope_reused=graph.tests != requested.tests)
    try:
        try:
            if key is None:
                key = graph_api.configuration(graph, exe, compiler, env)
        except graph_api.RestoreRequired as exc:
            raise VerificationError("restore_required", "restore", str(exc)) from exc
        if retired is not None:
            lease = stack.enter_context(session.borrow(
                key, compiler, ticket=retired.ticket, test_only=retired.test_only,
            ))
            if (not lease.resumed_bytes or lease.previous != retired.proof
                    or lease.test_only != retired.test_only):
                raise VerificationError("build_busy", "build", "idle receipt expired, retry selection")
            if lease.test_only:
                info["compiler_skipped"] = "verified_products"
        else:
            lease = stack.enter_context(session.borrow(key, compiler))
        if hint and lease.previous is not checked:
            # A lease can expire while hashing the candidate. Never compile
            # a wider scope on the strength of an expired publication.
            raise VerificationError("build_busy", "build", "build scope expired, retry selection")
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
        if getattr(lease, "resumed_bytes", 0):
            # Only the exact receipt re-hashed during this transaction may
            # skip another identical read. Ordinary replay always rechecks.
            if retired is not None:
                checked = lease.previous
            elif prechecked is not None and lease.previous == prechecked:
                checked = lease.previous
            else:
                checked = None
            info["resumed_receipt_bytes"] = lease.resumed_bytes
        info.update(compiler_pid=lease.pid, compiler_reused=lease.reused,
                    product_receipt=lease.previous is not None)

        def current():
            return stable() and key == graph_api.configuration(graph, exe, compiler, env)

        if retired is not None and retired.repair is not None:
            try:
                info["repair"] = retired.repair.publish(graph, lease.previous, current)
            except (OSError, ValueError, RuntimeError) as exc:
                raise VerificationError("inputs_changed", "build", str(exc)) from exc
            info["recovery"] = "verified_dependency_copy"
        proof, compiled, dirty = _build(spawn, exe, sdk, graph, lease, info, current, checked=checked)
    finally:
        info["build_ms"] = _elapsed(started)
    info.update(forced=_names(dirty), compiled=_names(compiled), compiled_count=len(compiled),
                reused_count=len(graph.projects) - len(compiled), artifacts_sha256=proof.stamp)
    try:
        if not stable() or key != graph_api.configuration(graph, exe, compiler, env):
            raise VerificationError("inputs_changed", "build")
    except (OSError, graph_api.RestoreRequired, graph_api.InvalidBuild) as exc:
        raise VerificationError("inputs_changed", "build") from exc
    assemblies = proof.assemblies(requested)
    started = time.perf_counter()
    plan = None
    info["test_runner"] = "vstest"
    try:
        declared = getattr(lease, "declarations", None)
        if (proof.inventory or declared) and os.environ.get("CHIMERA_DOTNET_ADAPTER") != "0":
            from . import dotnet_adapter

            plan = dotnet_adapter.select(sdk, graph, proof, assemblies, declared=declared)
        if plan:
            info["test_runner"] = "xunit_adapter"
            if declared:
                info["declared_facts"] = sum(len(cases) for cases in declared.values())
                info["declarations_sha256"] = graph_api.digest(sorted((p, sorted(v)) for p, v in declared.items()))
                proof = replace(proof, inventory={})
            suites = dotnet_adapter.execute(plan, spawn, exe, proof.inventory, info, result, declared=declared)
        else:
            with tempfile.TemporaryDirectory(prefix="chimera-trx-") as directory:
                run = spawn([exe, str(sdk / "vstest.console.dll"), *map(str, assemblies.values()), "--Parallel",
                             "--logger:trx", "--ResultsDirectory:" + directory])
                result["stdout"] = str(run.get("stdout") or "")[-4000:]
                result["stderr"] = str(run.get("stderr") or "")[-2000:]
                if run.get("timed_out"):
                    raise VerificationError("timeout", "test")
                rc = run.get("exit_code")
                if bool(run.get("ok")) != (rc == 0):
                    raise EvidenceError("inconsistent VSTest status")
                inventory = dict(proof.inventory)
                suites = read_suites(Path(directory), assemblies, rc, run.get("stdout") or "",
                                     inventory=inventory)
                proof = replace(proof, inventory=inventory)
        info["inventory_sha256"] = graph_api.digest(sorted((p, proof.inventory[p]) for p in assemblies))
    except EvidenceError as exc:
        error = "tests_failed" if not plan and not run.get("ok") else "no_tests_run"
        raise VerificationError(error, "test_evidence", str(exc)) from exc
    finally:
        info["test_ms"] = _elapsed(started)
    return Batch(suites, graph, proof, lease, exe, compiler, key, plan)
