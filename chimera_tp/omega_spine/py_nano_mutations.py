"""Opt-in Python mutation checks for trusted local project tests.

Each Python child installs a single-module import hook, validates the
source hash, then runs pytest without writing bytecode. No source file edits.
"""
from __future__ import annotations

import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
import site
import subprocess
import sys
import tempfile
import time


def _digest(data):
    return sha256(data).hexdigest()


def variants(tree, symbol):
    scope = tree
    if symbol != "*":
        for name in symbol.split("."):
            matches = [node for node in scope.body if isinstance(
                node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            ) and node.name == name]
            if len(matches) != 1:
                raise ValueError("use an unambiguous function or class name")
            scope = matches[0]
    swap = {
        ast.Lt: ast.GtE, ast.LtE: ast.Gt, ast.Gt: ast.LtE, ast.GtE: ast.Lt,
        ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.In: ast.NotIn, ast.NotIn: ast.In,
        ast.Is: ast.IsNot, ast.IsNot: ast.Is, ast.And: ast.Or, ast.Or: ast.And,
        ast.Add: ast.Sub, ast.Sub: ast.Add,
    }
    for node in ast.walk(scope):
        key = f"{getattr(node, 'lineno', 0)}.{getattr(node, 'col_offset', 0)}"
        if isinstance(node, (ast.If, ast.IfExp, ast.While)):
            yield key + ".negate", node, "test", ast.UnaryOp(op=ast.Not(), operand=deepcopy(node.test))
        if isinstance(node, ast.Return) and node.value and not (
            isinstance(node.value, ast.Constant) and node.value.value is None
        ):
            yield key + ".return", node, "value", ast.Constant(value=None)
        if isinstance(node, (ast.BoolOp, ast.BinOp)) and type(node.op) in swap:
            yield key + ".operator", node, "op", swap[type(node.op)]()
        if isinstance(node, ast.Compare):
            for i, op in enumerate(node.ops):
                if type(op) in swap:
                    ops = list(node.ops)
                    ops[i] = swap[type(op)]()
                    yield key + ".compare" + str(i), node, "ops", ops
        if isinstance(node, ast.Constant) and type(node.value) in (int, bool):
            n = node.value
            yield key + ".constant", node, "value", not n if type(n) is bool else n + 1


def plan(source, symbol, limit):
    if not 1 <= limit <= 48:
        raise ValueError("expected 1..48 variants")
    choices = list(dict.fromkeys(key for key, *_ in variants(ast.parse(source), symbol)))
    n = min(limit, len(choices))
    if n < 2:
        return choices[:n]
    return [choices[round(i * (len(choices) - 1) / (n - 1))] for i in range(n)]


class _Overlay(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, root, spec):
        self.name = spec["module"]
        self.file = root / spec["file"]
        self.spec = spec
        self.loaded = 0

    def find_spec(self, fullname, path=None, target=None):
        if fullname == self.name:
            return importlib.util.spec_from_file_location(fullname, self.file, loader=self)
        return None

    def exec_module(self, module):
        source = self.file.read_bytes()
        if _digest(source) != self.spec["sha256"]:
            raise ValueError("source drift")
        tree = ast.parse(source)
        if self.spec["site"]:
            matches = [v for v in variants(tree, self.spec["symbol"]) if v[0] == self.spec["site"]]
            if len(matches) != 1:
                raise ValueError("unknown or ambiguous site")
            _, node, field, replacement = matches[0]
            setattr(node, field, replacement)
        code = compile(ast.fix_missing_locations(tree), str(self.file), "exec", dont_inherit=True)
        exec(code, module.__dict__)
        self.loaded += 1


class _Outcome:
    def __init__(self):
        self.ids = []
        self.failed = []
        self.passed = 0
        self.invalid = False

    def pytest_collection_finish(self, session):
        self.ids = [item.nodeid for item in session.items]

    def pytest_runtest_logreport(self, report):
        if report.skipped or hasattr(report, "wasxfail") or (report.when != "call" and report.failed):
            self.invalid = True
        elif report.when == "call":
            if report.failed:
                self.failed.append(report.nodeid)
            elif report.passed:
                self.passed += 1


def _worker():
    spec = json.load(sys.stdin)
    # -I and the temporary HOME hide pip --user dependencies. Only restore
    # the active parent installation directory, without running .pth files.
    if spec.get("user_site"):
        sys.path.append(spec["user_site"])
    import pytest

    root = Path.cwd()
    sys.path.insert(0, str(root))
    patch = _Overlay(root, spec)
    if patch.name in sys.modules:
        raise RuntimeError("target imported before overlay")
    sys.meta_path.insert(0, patch)
    result = _Outcome()
    status = pytest.main(["-x", "-q", "-p", "no:cacheprovider", "--tb=no", *spec["tests"]], plugins=[result])
    outcome = "unverified"
    if result.ids and patch.loaded == 1 and not result.invalid:
        if status == 0 and len(result.ids) == result.passed:
            outcome = "pass"
        elif status == 1 and len(result.failed) == 1:
            outcome = "detected"
    print("NANO_CHECK " + json.dumps({
        "site": spec["site"], "loaded": patch.loaded, "status": int(status), "outcome": outcome,
        "tests": len(result.ids), "suite_hash": _digest(json.dumps(result.ids).encode()),
        "failed": result.failed[:1],
    }), flush=True)


def _run(root, spec):
    user_site = site.getusersitepackages()
    if site.ENABLE_USER_SITE and user_site in sys.path and os.path.isabs(user_site):
        spec = {**spec, "user_site": user_site}
    with tempfile.TemporaryDirectory(prefix="nano-py-") as home:
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "SYSTEMROOT", "WINDIR", "LANG", "CHIMERA_NANO_JS_ADAPTER",
        }}
        env.update(HOME=home, USERPROFILE=home, TEMP=home, TMP=home, TMPDIR=home,
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", CHIMERA_AKASHIC_DB=str(Path(home) / "ops.sqlite3"))
        try:
            run = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", __file__, "--worker"],
                cwd=root, env=env, capture_output=True, timeout=45, input=json.dumps(spec).encode(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            lines = [line[11:] for line in run.stdout.splitlines() if line.startswith(b"NANO_CHECK ")]
            if run.returncode == 0 and len(lines) == 1:
                return json.loads(lines[0])
            reason = "worker_exit_" + str(run.returncode) if run.returncode else "invalid_worker_output"
            if b"No module named 'pytest'" in run.stderr:
                reason = "pytest_unavailable"
        except (subprocess.TimeoutExpired, ValueError, OSError) as exc:
            reason = type(exc).__name__
        return {"site": spec["site"], "outcome": "unverified", "reason": reason}


def evaluate(root, module, symbol, tests, limit=12, jobs=1):
    root = Path(root).resolve(strict=True)
    if (not module.startswith("chimera_tp.") or not all(s.isidentifier() for s in module.split("."))
            or not 1 <= jobs <= 4 or not tests):
        raise ValueError("select a Chimera module, tests and 1..4 workers")
    source = root.joinpath(*module.split(".")).with_suffix(".py").resolve(strict=True)
    source.relative_to(root / "chimera_tp")
    file = source.relative_to(root).as_posix()
    checked = []
    hashes = {file: _digest(source.read_bytes())}
    for test in tests:
        name, _, selector = test.partition("::")
        path = (root / name).resolve(strict=True)
        path.relative_to(root / "tests")
        if path.suffix != ".py":
            raise ValueError("only Python tests below tests/ are accepted")
        rel = path.relative_to(root).as_posix()
        hashes[rel] = _digest(path.read_bytes())
        checked.append(rel + ("::" + selector if selector else ""))
    sites = plan(source.read_bytes(), symbol, limit)
    spec = dict(module=module, symbol=symbol, file=file, tests=checked, sha256=hashes[file])
    report = {**spec, "hashes": hashes, "jobs": jobs, "review_only": True, "status": "baseline_rejected"}
    start = time.monotonic()

    def run(site):
        return _run(root, {**spec, "site": site})

    baseline = report["baseline"] = run(None)
    if baseline["outcome"] != "pass":
        return report
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        results = list(pool.map(run, sites))
    for row in results:
        if row.get("suite_hash") != baseline["suite_hash"]:
            row["outcome"] = "unverified"
    control = run(None)
    stable = baseline == control and all(_digest((root / p).read_bytes()) == h for p, h in hashes.items())
    killed = sum(r["outcome"] == "detected" for r in results)
    ok = stable and len(results) >= 10 and killed / len(results) >= 0.85 and all(
        r["outcome"] in {"pass", "detected"} for r in results
    )
    return dict(report, killed=killed, tested=len(results), mutations=results, control=control,
                stable=stable, elapsed_ms=round((time.monotonic() - start) * 1000),
                status="ready_for_review" if ok else "needs_stronger_tests")


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        _worker()
    else:
        cli = argparse.ArgumentParser(description=__doc__)
        cli.add_argument("module")
        cli.add_argument("symbol")
        cli.add_argument("tests", nargs="+")
        cli.add_argument("--jobs", type=int, default=1)
        cli.add_argument("--limit", type=int, default=12)
        cli.add_argument("--output", type=Path)
        args = cli.parse_args()
        result = evaluate(Path.cwd(), args.module, args.symbol, args.tests, args.limit, args.jobs)
        if args.output:
            with args.output.open("x", encoding="utf-8") as f:
                json.dump(result, f, indent=2)
                f.write("\n")
        print(json.dumps({k: v for k, v in result.items() if k != "mutations"}))
        sys.exit(0 if result["status"] == "ready_for_review" else 1)
