"""Replay an edit, equal-sized repair and regression through an installed release.

On Linux, invoke measure() from inside peer_guard.reserve in a verified cgroup.
.NET requires a restored xUnit toolchain and is explicitly opt-in.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def write(root, path, text):
    dest = root / path
    dest.parent.mkdir(exist_ok=True, parents=True)
    dest.write_text(text, encoding="utf-8")
    return dest


def node_case(root, ext):
    for n in range(7):
        write(root, f"a{n}.test.mjs", "import test from 'node:test'; test('unrelated',()=>{});\n")
    suffix = ": number" if ext in {"mts", "ts", "cts"} else ""
    if ext in {"cjs", "cts"}:
        core = write(root, f"src/core.{ext}", f"const n{suffix} = 2; module.exports = {{n}};\n")
        write(root, f"src/api.{ext}", f"module.exports = require('./core.{ext}');\n")
        test = f"z.test.{ext}"
        write(root, test, f"""const test = require('node:test');
const assert = require('node:assert/strict');
const {{n}} = require('./src/api.{ext}');
test('correct arithmetic', () => assert.equal(n, 3));
""")
        return core, [test]
    if ext in {"js", "ts"}:
        write(root, "package.json", '{"type":"module"}\n')
    core = write(root, f"src/core.{ext}", f"export const n{suffix} = 2;\n")
    write(root, f"src/api.{ext}", f"export {{n}} from './core.{ext}';\n")
    test = f"z.test.{ext}"
    write(root, test, f"""import test from "node:test";
import assert from "node:assert/strict";
import {{n}} from "./src/api.{ext}";
test("correct arithmetic", () => assert.equal(n, 3));
""")
    return core, [test]


def node_batch_case(root, kind):
    """Keep two real suites and eight changed files in both batch fixtures."""
    core = write(root, "core.cjs", "module.exports = 2;\n")
    for i in range(7):
        write(root, f"unused_{i}.cjs", f"const n = {i}; throw Error('syntax only');\n")
    write(root, "direct.test.cjs", """const test = require('node:test');
const n = require('./core.cjs');
test('direct', () => require('node:assert').ok(n > 0));
""")
    actual = ("String(require('./core.cjs'))" if kind == "batch"
              else "`${require('./core.cjs')}`")
    write(root, "indirect.test.cjs", f"""const test = require('node:test');
const value = {actual};
test('value', () => require('node:assert').strictEqual(value, '3'));
""")
    return core, ["direct.test.cjs", "indirect.test.cjs"]


def dotnet_case(root):
    packages = """
    <PackageReference Include="Microsoft.NET.Test.Sdk" Version="17.14.1" />
    <PackageReference Include="xunit" Version="2.9.3" />
    <PackageReference Include="xunit.runner.visualstudio" Version="3.1.4" />"""
    tests = []
    for name, dep in (("Core", None), ("Api", "Core"), ("Direct.Tests", "Core"), ("Indirect.Tests", "Api")):
        test = name.endswith(".Tests")
        link = f'<ProjectReference Include="../{dep}/{dep}.csproj" />' if dep else ""
        path = f"{name}/{name}.csproj"
        write(root, path, f"""<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup><TargetFramework>net10.0</TargetFramework></PropertyGroup>
  <ItemGroup>
    {link}{packages if test else ""}
  </ItemGroup>
</Project>
""")
        if test:
            tests.append(path)
            subprocess.run(["dotnet", "restore", path, "-p:NuGetAudit=false", "--verbosity", "quiet"],
                           cwd=root, check=True, timeout=90, stdout=sys.stderr)
    main = write(root, "Core/Calc.cs", "public class Calc { public static int Value() => 2; }\n")
    write(root, "Api/Service.cs", "public class Service { public static int Total() => Calc.Value(); }\n")
    write(root, "Direct.Tests/CalcTests.cs", """using Xunit;
public class CalcTests { [Fact] public void Nonnegative() => Assert.True(Calc.Value() >= 0); }
""")
    write(root, "Indirect.Tests/FeatureTests.cs", """using Xunit;
public class FeatureTests { [Fact] public void Total() => Assert.Equal(3, Service.Total()); }
""")
    return main, tests


def measure(kinds=("mjs", "mts"), *, cycle=False, debug=False):
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
    if sys.platform.startswith("linux"):
        from chimera_tp.platform.peer_guard import in_verified_slot
        if not in_verified_slot():
            raise RuntimeError("guarded_build_required")

    results = []
    with tempfile.TemporaryDirectory(prefix="chimera-proof-") as scratch:
        base = Path(scratch)
        runtime = OmegaSpineRuntime(ops_dir=base / "ops", ephemeral=True, enable_dotnet_build=False)
        try:
            for kind in kinds:
                root = base / kind
                root.mkdir()
                if kind == "dotnet":
                    core, expected = dotnet_case(root)
                elif kind in ("batch", "interpolation"):
                    core, expected = node_batch_case(root, kind)
                else:
                    core, expected = node_case(root, kind)
                changed = [core.relative_to(root).as_posix()]
                if kind in ("batch", "interpolation"):
                    changed.extend(f"unused_{i}.cjs" for i in range(7))
                original = core.read_text(encoding="utf-8")
                info = core.stat()
                previous = ""
                for value in (2, 3, 2):
                    core.write_text(original.replace("2", str(value)), encoding="utf-8")
                    os.utime(core, ns=(info.st_atime_ns, info.st_mtime_ns))
                    assert core.stat().st_size == info.st_size and core.stat().st_mtime_ns == info.st_mtime_ns
                    args = dict(repo=str(root), changed_files=changed,
                                offload="local", timeout_s=90, auto_harvest=False)
                    tool = "chimera_commit_verify"
                    if cycle:
                        tool = "chimera_hive_cortex"
                        args.update(action="agent_cycle", goal="verify", previous=previous)
                    before = time.monotonic()
                    result = runtime.mcp.call_tool(tool, args)
                    ms = round((time.monotonic() - before) * 1000, 3)
                    previous = result.get("context_id", "")
                    proof = result.get("verify") or result
                    plan = result.get("plan") or result.get("selection") or {}
                    count = [s.get("passed") for s in proof.get("suites", [])]
                    row = dict(kind=kind, expected=value == 3, ok=bool(result.get("ok")),
                               runner=proof.get("runner"), error=proof.get("error"), ms=ms,
                               tests=plan.get("tests", []), target=expected, passed=count,
                               cache_hit=proof.get("cache_hit"), files_read=result.get("files_read"))
                    results.append(row)
                    if debug:
                        print(row, str(proof.get("diagnostic") or proof.get("stderr") or "")[-360:],
                              flush=True, file=sys.stderr)
        finally:
            runtime.close()
    return results


def proof_matches(rows, kinds):
    """Demand the expected failing suite, not merely a nonzero process status."""
    if len(rows) != 3 * len(kinds):
        return False
    for i, row in enumerate(rows):
        kind = kinds[i // 3]
        expected = i % 3 == 1
        runner = "dotnet_test" if kind == "dotnet" else "node_test"
        if (row.get("kind") != kind or row.get("expected") is not expected
                or row.get("ok") is not expected or row.get("runner") != runner
                or row.get("cache_hit") is not False
                or row.get("error") != (None if expected else "tests_failed")):
            return False
        target = row.get("target") or []
        actual = row.get("tests") or []
        passed = row.get("passed") or []
        if not target or sorted(actual) != sorted(target) or len(actual) != len(passed):
            return False
        for path, count in zip(actual, passed):
            correct = int(expected or path in {"Direct.Tests/Direct.Tests.csproj", "direct.test.cjs"})
            if count != correct:
                return False
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("release", type=Path)
    parser.add_argument("--dotnet", action="store_true")
    parser.add_argument("--cycle", action="store_true")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--node-variants", action="store_true",
                        help="Also replay native JS, TS and CommonJS variants")
    parser.add_argument("--node-batch", action="store_true",
                        help="Include eight-file syntax batches and template interpolation tests")
    parser.add_argument("--require-proof", action="store_true",
                        help="Fail unless every mutation and its exact suite counts match")
    args = parser.parse_args()
    release = args.release.resolve()
    sys.path.insert(0, str(release))
    import chimera_tp
    if Path(chimera_tp.__file__).resolve().parents[1] != release:
        parser.error("the imported package does not match the selected release")
    kinds = ["mjs", "mts"]
    if args.node_variants:
        kinds.extend(["js", "ts", "cjs", "cts"])
    if args.node_batch:
        kinds.extend(["batch", "interpolation"])
    if args.dotnet:
        kinds.append("dotnet")
    rows = measure(kinds, cycle=args.cycle, debug=args.debug)
    print(json.dumps(rows))
    if args.require_proof and not proof_matches(rows, kinds):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
