"""Run every impacted suite, with per-suite evidence and no external proof reuse."""
from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from ..platform.verification_inputs import capture, environment_id
from .polyglot_impact import impact, language


# Node --check can parse typed CommonJS as ordinary JS, even when the
# same file loads correctly under node --test. Compile the stripped source
# in its real module format. Never invoke the functions or link the modules.
_NODE_CHECK = r"""
const fs = require('node:fs');
const {dirname, extname, join, resolve} = require('node:path');
const {pathToFileURL} = require('node:url');
const {stripTypeScriptTypes} = require('node:module');
const vm = require('node:vm');

const typed = /\.(?:ts|cts|mts)$/i;
if (typeof vm.SourceTextModule !== 'function' ||
    (process.argv.slice(1).some(name => typed.test(name)) &&
     typeof stripTypeScriptTypes !== 'function')) {
    console.error('Native syntax checking is unavailable');
    process.exit(78);
}

function format(file) {
    const extension = extname(file).toLowerCase();
    if (extension === '.cts' || extension === '.cjs') return 'commonjs';
    if (extension === '.mts' || extension === '.mjs') return 'module';
    // Only manifests inside the captured workspace can select a format.
    for (let dir = dirname(file); ; dir = dirname(dir)) {
        const pkg = join(dir, 'package.json');
        if (fs.existsSync(pkg)) {
            const manifest = fs.readFileSync(pkg, 'utf8').replace(/^\uFEFF/, '');
            return JSON.parse(manifest).type || 'auto';
        }
        if (dir === process.cwd() || dirname(dir) === dir) return 'auto';
    }
}

function parse(file) {
    const kind = format(file);
    const source = fs.readFileSync(file, 'utf8').replace(/^\uFEFF/, '');
    const code = typed.test(file) ? stripTypeScriptTypes(source, {mode: 'strip'}) : source;
    if (kind !== 'module') {
        try {
            vm.compileFunction(code, ['exports', 'require', 'module', '__filename', '__dirname'],
                               {filename: file});
            return;
        } catch (error) {
            if (kind === 'commonjs' || !(error instanceof SyntaxError)) throw error;
        }
    }
    new vm.SourceTextModule(code, {identifier: pathToFileURL(file).href});
}

for (const name of process.argv.slice(1)) {
    try {
        parse(resolve(name));
    } catch (error) {
        console.error(name, error.stack || error.message);
        process.exitCode = 1;
        break;
    }
}
"""


def _node_checks(exe, repo, changed):
    # Keep the inexpensive native --check path for one plain JavaScript
    # file. Larger changes share a compiler process, never a lexical scope.
    paths = ["./" + path for path in changed
             if path.lower().endswith((".ts", ".mts", ".cts", ".js", ".mjs", ".cjs"))
             and (repo / path).is_file()]
    if len(paths) == 1 and paths[0].lower().endswith((".js", ".mjs", ".cjs")):
        yield [exe, "--check", paths[0]]
        return
    prefix = [exe, "--experimental-vm-modules", "--input-type=commonjs", "--eval", _NODE_CHECK, "--"]
    # Leave room for quoting, the executable and compiler source on Windows.
    batch = []
    units = 0
    for path in paths:
        cost = len(path.encode("utf-16-le")) // 2 + 4
        if batch and units + cost > 24000:
            yield [*prefix, *batch]
            batch = []
            units = 0
        batch.append(path)
        units += cost
    if batch:
        yield [*prefix, *batch]


def _node_count(text, path):
    # Node reports an empty file as a single passing subtest named after
    # the file. Require the final TAP summary and an actual named test.
    totals = re.findall(r"(?m)^# pass (\d+)\s*$", text)
    names = re.findall(r"(?m)^# Subtest: (.+)$", text)
    if not totals or not names or not re.search(r"(?m)^# fail 0\s*$", text):
        return 0
    name = names[0].strip().replace("\\", "/").removeprefix("./")
    if len(names) == 1 and (name == path or name.endswith("/" + path)):
        return 0
    return int(totals[-1])


def _trx_count(folder):
    from xml.etree import ElementTree
    passed = 0
    for path in folder.glob("*.trx"):
        if path.is_symlink() or path.stat().st_size > 16 * 1024 * 1024:
            return 0
        count = 0
        try:
            # Early exit on a failure must also close the Windows file handle.
            with path.open("rb") as stream:
                for _, node in ElementTree.iterparse(stream):
                    if node.tag.rsplit("}", 1)[-1] == "UnitTestResult":
                        outcome = node.get("outcome")
                        if outcome not in ("Passed", "NotExecuted"):
                            return 0
                        count += outcome == "Passed"
                    node.clear()
        except (ElementTree.ParseError, OSError):
            return 0
        if not count:
            return 0
        passed += count
    return passed


def _build_dotnet(spawn, exe, repo, tests):
    """Rebuild shared references once when the selected SDK supports SLNX."""
    flags = ["--no-incremental", "--no-restore", "--nologo", "-v:q",
             "-p:UseSharedCompilation=false", "-nodeReuse:false"]
    if len(tests) > 1 and len({Path(t).stem.casefold() for t in tests}) == len(tests):
        version = spawn([exe, "--version"])
        match = re.match(r"(\d+)\.(\d+)\.(\d+)", version.get("stdout", "").strip())
        if match and tuple(map(int, match.groups())) >= (9, 0, 200):
            from xml.etree import ElementTree as xml
            solution = xml.Element("Solution")
            for test in tests:
                xml.SubElement(solution, "Project", Path=(repo / test).as_posix())
            with tempfile.TemporaryDirectory(prefix="chimera-build-") as directory:
                path = Path(directory) / "Selected.slnx"
                xml.ElementTree(solution).write(path, encoding="utf-8")
                return spawn([exe, "build", str(path), *flags]), "solution"
    for test in tests:
        built = spawn([exe, "build", "./" + test, *flags])
        if not built.get("ok"):
            return built, "project"
    return built, "project"


def _run_dotnet(spawn, exe, test):
    flags = ["./" + test, "--no-restore", "--nologo"]
    with tempfile.TemporaryDirectory(prefix="chimera-trx-") as folder:
        run = spawn([exe, "test", *flags, "--no-build", "--logger", "trx",
                     "--results-directory", folder])
        return run, _trx_count(Path(folder))


def verify(server, repo, changed, args, timeout):
    with ExitStack() as stack:
        return _verify(server, repo, changed, args, timeout, stack)


def _verify(server, repo, changed, args, timeout, stack):
    started = time.perf_counter()
    if sys.platform.startswith("linux"):
        from ..platform.peer_guard import guarded_build_required, in_verified_slot
        if not in_verified_slot():
            return guarded_build_required()

    expected = args.get("_selected_tests")
    kinds = {language(f) for f in changed} - {""}
    tools = {key: shutil.which(key) for key in kinds - {"python"}}
    runner = "polyglot" if len(kinds) > 1 else ("node_test" if "node" in kinds else "dotnet_test")
    result = dict(ok=False, repo=repo.as_posix(), runner=runner, changed_files=changed,
                  execution_node="local", cache_hit=False, suites=[], timeout_s=timeout,
                  stdout="", stderr="", exit_code=1, timed_out=False)
    policy = [runner, changed, timeout, sorted(tools.items())]
    generated = {"node_modules"} if "node" in kinds else set()
    if "dotnet" in kinds:
        generated.update(("obj", "bin", "TestResults"))

    def snapshot(manifest=None):
        return capture(repo, policy, executables=tuple(p for p in tools.values() if p),
                       generated_dirs=frozenset(generated), content_hashes=manifest)

    def stable():
        return environment_id() == env and snapshot() == before

    env = environment_id()
    manifest = {} if "dotnet" in kinds else None
    before = snapshot(manifest)
    result["blake2s"] = before.key

    def finish(error="", detail=""):
        result.update(ok=not error, elapsed_ms=round((time.perf_counter() - started) * 1000, 2),
                      receipt=before.receipt(reason=error or "external_toolchain"))
        if error:
            result["error"] = error
            result["stderr"] = (result["stderr"] + "\n" + (detail or error)).strip()[-2000:]
            result["exit_code"] = result["exit_code"] or 1
        else:
            result["exit_code"] = 0
        return result

    if args.get("offload") == "svhome":
        return finish("remote_inputs_unverified", "Run this plan inside a verified receiver slot.")
    if any(not exe for exe in tools.values()):
        return finish("runner_unavailable", ", ".join(k for k, v in tools.items() if not v))
    try:
        limit = int(args.get("test_limit") or 24)
    except (ValueError, TypeError, OverflowError):
        return finish("invalid_test_limit")
    if not before.reusable:
        # The receipt must represent every local input, even when the result
        # will not be cached. A partial snapshot cannot prove stability.
        result["snapshot_error"] = before.reason
        return finish("incomplete_snapshot", before.reason)
    if expected is not None and (not isinstance(expected, list) or len(expected) > 24
                                 or not all(isinstance(p, str) for p in expected)):
        return finish("invalid_selection")

    # A previous failure adds a suite to the graph walk. Rebuilding the same
    # graph a second time with the priority list is unnecessary. The set check
    # below still rejects an omitted dependency, a missing test or truncation.
    plan = impact(repo, changed, limit=limit, previous_failures=expected or ())
    result["selection"] = {k: plan[k] for k in ("tests", "matched", "scope", "warnings")}
    tests = plan["tests"]
    if expected is not None:
        if (set(tests) != set(expected) or "prior_test_missing" in plan["warnings"]
                or args.get("_source_digest", plan["source_digest"]) != plan["source_digest"]):
            result["retryable"] = True
            return finish("inputs_changed")
        tests = list(dict.fromkeys(expected))
        result["selection"]["tests"] = tests
    if not tests:
        return finish("no_tests_selected")
    if not plan["complete"]:
        return finish("incomplete_selection", ", ".join(plan["warnings"]))

    def spawn(argv, *, cwd=repo):
        remaining = timeout - (time.perf_counter() - started)
        if remaining <= 0:
            return dict(ok=False, timed_out=True, exit_code=-1, stdout="", stderr="verification timeout")
        scheduling = {}
        if sys.platform == "win32" and argv[0] == tools.get("dotnet"):
            scheduling.update(cpu_rate_pct=100, work_conserving=True)
            if len(argv) > 1 and Path(argv[1]).name == "vstest.console.dll":
                # The independent per-assembly counters are part of the proof.
                # Scope the console language to this child, never the daemon.
                scheduling["env"] = dict(os.environ, DOTNET_CLI_UI_LANGUAGE="en-US")
        return server.iron_cage.spawn_caged(
            argv, cwd=cwd, timeout_s=remaining, bypass_cache=True,
            use_singleflight=False, retain_result=False, **scheduling,
        )

    # Check the changed source too, even for tests with conditional imports.
    if "node" in kinds:
        for argv in _node_checks(tools["node"], repo, changed):
            gate = spawn(argv)
            if not gate.get("ok") or gate.get("exit_code") != 0 or gate.get("timed_out"):
                result.update(stage="syntax_gate", timed_out=bool(gate.get("timed_out")))
                error = "runner_unavailable" if gate.get("exit_code") == 78 else "syntax_error"
                return finish("timeout" if result["timed_out"] else error, gate.get("stderr") or argv[-1])

    failed = []
    batches = [[t] for t in tests if not t.endswith(".py")]
    py = [t for t in tests if t.endswith(".py")]
    if py:
        batches.append(py)
    projects = [path for path in tests if language(path) == "dotnet"]
    dotnet = None
    if projects:
        from . import dotnet_build
        try:
            dotnet = dotnet_build.run(stack, server.iron_cage, spawn, repo, tools["dotnet"], projects,
                                      manifest, env, stable, result)
        except dotnet_build.VerificationError as exc:
            result.update(stage=exc.stage, timed_out=exc.error == "timeout")
            if exc.error in ("inputs_changed", "build_busy"):
                result["retryable"] = True
            return finish(exc.error, str(exc))
        except (OSError, ValueError, RuntimeError) as exc:
            result.update(stage="build")
            return finish("unverified_build", str(exc))
        if dotnet is None:
            build, result["build_mode"] = _build_dotnet(spawn, tools["dotnet"], repo, projects)
            if not build.get("ok") or build.get("exit_code") != 0 or build.get("timed_out"):
                result.update(stage="build", timed_out=bool(build.get("timed_out")))
                return finish("timeout" if result["timed_out"] else "build_failed",
                              str(build.get("stdout", "")) + str(build.get("stderr", "")))
    for batch in batches:
        test = batch[0]
        kind = language(test)
        if time.perf_counter() - started >= timeout:
            result["timed_out"] = True
            return finish("timeout")
        if kind == "dotnet" and dotnet is not None:
            suite = dotnet.suites[test]
            result["suites"].append(suite)
            if suite["error"]:
                failed.append(suite["error"])
            continue
        count = None
        if kind == "dotnet":
            run, count = _run_dotnet(spawn, tools["dotnet"], test)
        elif kind == "node":
            run = spawn([tools["node"], "--test", "--test-reporter=tap", "./" + test])
            count = _node_count(run.get("stdout") or "", test)
        else:
            run = server._tool_commit_verify(dict(
                repo=str(repo), changed_files=[p for p in changed if language(p) == "python"],
                _selected_tests=batch, offload="local", auto_harvest=False, force=True, use_cache=False,
                timeout_s=max(.1, timeout - (time.perf_counter() - started)),
            ))
            if run.get("runner") not in ("pytest", "unittest"):
                count = 0
        ok = bool(run.get("ok") and run.get("exit_code") == 0 and not run.get("timed_out"))
        error = "" if ok else run.get("error") or "tests_failed"
        if ok and count == 0:
            error = "no_tests_run"
        result["suites"].append(dict(tests=batch, passed=count, ok=not error,
                                     exit_code=run.get("exit_code"), error=error))
        if error:
            failed.append(error)
            result["stderr"] = (result["stderr"] + "\n" + test + ": " + error + "\n"
                                + str(run.get("stderr") or "") + "\n" + str(run.get("stdout") or ""))[-2000:]
        result["stdout"] = (result["stdout"] + "\n" + str(run.get("stdout") or ""))[-4000:]
        if run.get("timed_out"):
            result["timed_out"] = True
            return finish("timeout")

    # A complete content snapshot covers the source files and graph metadata.
    # Comparing it also covers non-source inputs such as test fixtures.
    if not stable() or (dotnet is not None and not dotnet.publish(env)):
        result["retryable"] = True
        return finish("inputs_changed")
    return finish(failed[0] if failed else "")
