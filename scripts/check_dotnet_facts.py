"""Real Windows cold-start xUnit discovery, independent evidence and fallback controls."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import sys
import tempfile
import time
from xml.etree import ElementTree as xml

if __package__:
    from .verify_compiler_start import project_commands
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from verify_compiler_start import project_commands

EXTRA = r"""
using System;
using System.IO;
using Xunit;

namespace Checks {
    public class Evidence {
        [Fact] public void Sentinel() {
            var root = Path.GetFullPath("../../../../../", AppContext.BaseDirectory);
            File.AppendAllText(Path.Combine(root, "witness"), Environment.ProcessId + "\n");
            Assert.Equal("3", File.ReadAllText(Path.Combine(root, "external")));
        }
    }
}
"""
OTHER = {
    "skip": 'public class Other { [Fact(Skip="intentional")] public void OtherTest() {} }',
    "theory": ("public class Other { [Theory] [InlineData(2)] [InlineData(3)] "
               "public void OtherTest(int i) => Assert.True(i > 0); }"),
    "display": 'public class Other { [Fact(DisplayName="custom")] public void OtherTest() {} }',
    "base": ("public abstract class Parent { [Fact] public void FromParent() {} } "
             "public sealed class Other : Parent {}"),
    "custom": ("public class Extended : FactAttribute {} "
               "public class Other { [Extended] public void OtherTest() {} }"),
}
BUILD_DAMAGE = ("lost_list", "lost_receipt", "reader", "renamed", "assembly_hash", "count", "malformed")
TEST_DAMAGE = ("no_trx", "both_short", "both_skip", "duplicate", "wrong_class", "wrong_execution", "lost_event")
CASES = ("reference", "indexed", "indirect", "external", *OTHER, "assembly", "disabled", *BUILD_DAMAGE,
         *TEST_DAMAGE, "source_race", "product_race")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def same_stamp(path, old, new):
    before = path.stat()
    data = path.read_bytes()
    assert len(old) == len(new) and old in data
    path.write_bytes(data.replace(old, new, 1))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_mtime_ns == before.st_mtime_ns and path.stat().st_size == before.st_size


def damage_build(folder, name):
    index = folder / "Indirect.Tests.facts"
    receipt = folder / "Indirect.Tests.fact-receipt"
    assert receipt.read_text("utf-8-sig").strip() == sha(index.read_bytes())
    if name in {"lost_list", "lost_receipt"}:
        (index if name == "lost_list" else receipt).rename(folder / "absent")
    elif name == "reader":
        same_stamp(folder / "Chimera.FactIndex.dll", b"MZ", b"MX")
    elif name == "renamed":
        same_stamp(index, b"Sentinel", b"ChangedX")
    elif name == "malformed":
        receipt.write_bytes(receipt.read_bytes() + b"unsupported\n")
    else:
        # Exercise the other checks independently of the index digest.
        if name == "assembly_hash":
            old = index.read_bytes().split(b"\t")[1]
            same_stamp(index, old, b"0" * 64)
        elif name == "count":
            same_stamp(index, b"\t2\n", b"\t1\n")
        else:
            raise AssertionError(name)
        receipt.write_bytes(sha(index.read_bytes()).encode("ascii") + b"\n")


def damage_test(folder, run, name):
    report, = folder.glob("*.trx")
    events = folder / "adapter.events"
    tree = xml.parse(report)
    definitions = tree.find("{*}TestDefinitions")
    results = tree.find("{*}Results")
    entries = tree.find("{*}TestEntries")
    counts = tree.find(".//{*}Counters")
    selected, = [item for item in definitions if item.get("name", "").endswith(".Sentinel")]
    key = selected.get("id")
    row, = [item for item in results if item.get("testId") == key]
    method = selected.find("{*}TestMethod")
    lines = events.read_text(encoding="ascii").splitlines()
    assert len(lines) == 2 and len(definitions) == 2 and counts.get("total") == "2"
    if name == "no_trx":
        report.rename(folder / "absent")
        return
    if name == "wrong_execution":
        selected.find("{*}Execution").set("id", "different")
    elif name == "wrong_class":
        method.set("className", "Another")
    elif name == "duplicate":
        other, = [item for item in definitions if item.get("id") != key]
        method.attrib.update(other.find("{*}TestMethod").attrib)
        selected.set("name", other.get("name"))
    elif name in {"lost_event", "both_short", "both_skip"}:
        lines = [line for line in lines if not line.startswith(key)]
        assert len(lines) == 1
        if name != "lost_event":
            counts.set("executed", "1")
            counts.set("passed", "1")
            if name == "both_short":
                counts.set("total", "1")
                definitions.remove(selected)
                results.remove(row)
                entry, = [item for item in entries if item.get("testId") == key]
                entries.remove(entry)
                run["stdout"], n = re.subn(r"(Chimera adapter complete \d+) 2", r"\1 1", run["stdout"])
                assert n == 1
            else:
                counts.set("notExecuted", "1")
                row.set("outcome", "NotExecuted")
                lines.append(key + "\tSkipped")
        events.write_text("\n".join(lines) + "\n", encoding="ascii")
    else:
        raise AssertionError(name)
    tree.write(report, encoding="utf8")


def run_case(name, runtime, scratch, factory):
    root = scratch / "source with spaces"
    root.mkdir()
    core, tests = factory(root)
    if name != "indirect":
        same_stamp(core, b"=> 2;", b"=> 3;")
    body = EXTRA + OTHER.get(name, "")
    if name == "assembly":
        body = body.replace("using Xunit;", "using Xunit;\n[assembly: CollectionBehavior(DisableTestParallelization = true)]")
    (root / "Indirect.Tests/Evidence.cs").write_bytes(body.encode())
    external = scratch / "external"
    external.write_bytes(b"2" if name == "external" else b"3")
    witness = scratch / "witness"
    commands = []
    original = runtime.iron_cage.spawn_caged

    def observe(argv, **kwargs):
        result = original(argv, **kwargs)
        command = Path(argv[1]).name.lower()
        assert not result["singleflight_hit"] and not result["timed_out"]
        assert result["caged"]["job_attached"] and result["detached_stdio"]
        assert result["pid"] == result["caged"]["pid"] > 0
        commands.append([command, result["exit_code"], result["pid"]])
        if command == "msbuild.dll" and name in BUILD_DAMAGE:
            damage_build(Path(argv[2]).parent, name)
        if command == "exec" and Path(argv[-3]).name == "Indirect.Tests.dll":
            if name in TEST_DAMAGE:
                damage_test(Path(argv[-1]), result, name)
            elif name == "source_race":
                same_stamp(core, b"=> 3;", b"=> 2;")
            elif name == "product_race":
                same_stamp(Path(argv[-3]).with_name("Core.dll"), b"MZ", b"MX")
        return result

    runtime.iron_cage.spawn_caged = observe
    try:
        start = time.perf_counter_ns()
        args = dict(repo=str(root), changed_files=["Core/Calc.cs"], offload="local", timeout_s=90, auto_harvest=False)
        result = runtime.mcp.call_tool("chimera_commit_verify", args)
        elapsed = time.perf_counter_ns() - start
    finally:
        runtime.iron_cage.spawn_caged = original
    observed = list(map(int, witness.read_text().splitlines())) if witness.exists() else []
    build = result.get("build", {})
    suites = result.get("suites", [])
    row = dict(case=name, ns=elapsed, ok=result.get("ok"), error=result.get("error"),
               stage=result.get("stage"), cache_hit=result.get("cache_hit"), commands=commands,
               build=build, witness=observed, tests=tests, code=sha(body.encode()),
               counts=[[r["passed"], r["failed"], r["skipped"]] for r in suites])
    expected = None
    if name in BUILD_DAMAGE:
        expected = "unverified_build"
    elif name in TEST_DAMAGE:
        expected = "no_tests_run"
    elif name.endswith("_race"):
        expected = "inputs_changed"
    elif name in {"external", "indirect"}:
        expected = "tests_failed"
    print(name, round(elapsed / 1e6, 2), build.get("fact_index"), build.get("test_runner"),
          row["error"], row["counts"], len(observed), flush=True)
    assert row["error"] == expected and row["ok"] is (expected is None), (row, result.get("stderr"))
    assert row["cache_hit"] is False and build["compiler_reused"] is False
    commands = project_commands(build, commands)
    assert [c[0] for c in commands[:2]] == ["--version", "msbuild.dll"]
    if name in BUILD_DAMAGE:
        assert row["stage"] == "build" and len(commands) == 2 and not suites and not observed
        return row
    assert len(observed) == 1 and observed[0] > 0
    if name in OTHER or name in {"assembly", "reference", "disabled"}:
        assert build["test_runner"] == "vstest" and [c[0] for c in commands[2:]] == ["vstest.console.dll"]
        if name in OTHER or name == "assembly":
            assert build["fact_index"] == "unsupported"
        else:
            assert "fact_index" not in build
    else:
        assert build["fact_index"] == "verified" and build["declared_facts"] == 3
        assert build["test_runner"] == "xunit_adapter" and [c[0] for c in commands[2:]] == ["exec", "exec"]
        pids = {v[2] for v in commands[2:]}
        assert len(pids) == 2 and pids == set(build["test_pids"]) and observed[0] in pids
    if name in TEST_DAMAGE:
        assert row["stage"] == "test_evidence" and not suites and "inventory_sha256" not in build
    elif name.endswith("_race"):
        assert result["retryable"]
    else:
        extra = 2 if name == "theory" else int(name in OTHER and name != "skip")
        failed = int(bool(expected))
        assert [r["tests"][0] for r in suites] == tests
        assert row["counts"] == [[1, 0, 0], [2 + extra - failed, failed, int(name == "skip")]]
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    log = args.out.with_suffix(".jsonl")
    if os.name != "nt" or not __debug__ or args.out.exists() or log.exists():
        parser.error("use Windows with assertions and unused output paths")
    root = args.release.resolve()
    sys.path.insert(0, str(root))
    import psutil
    from chimera_tp.omega_spine import dotnet_facts as facts
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime

    assert Path(facts.__file__).resolve().parents[2] == root
    assert sha(facts.task_path().read_bytes()) == facts.TASK_SHA256
    fixture = Path(__file__).with_name("measure_polyglot_verification.py")
    factory = runpy.run_path(str(fixture))["dotnet_case"]
    rows = []
    os.environ["CHIMERA_DOTNET_DETACHED"] = "1"
    for name in CASES:
        os.environ["CHIMERA_DOTNET_FACTS"] = "0" if name == "reference" else "1"
        os.environ["CHIMERA_DOTNET_ADAPTER"] = "0" if name == "disabled" else "1"
        with tempfile.TemporaryDirectory(prefix="chimera-facts-") as temp:
            scratch = Path(temp)
            rt = OmegaSpineRuntime(ops_dir=scratch / "ops", ephemeral=True, enable_dotnet_build=False)
            try:
                row = run_case(name, rt, scratch, factory)
            finally:
                rt.close()
            assert not psutil.pid_exists(row["build"]["compiler_pid"])
            row["closed"] = True
            rows.append(row)
            with log.open("a", encoding="utf8") as stream:
                print(json.dumps(row, allow_nan=False, separators=(",", ":")), file=stream)
    assert len({r["build"]["inventory_sha256"] for r in rows[:4]}) == 1
    result = dict(release=root.name, task=facts.TASK_SHA256, rows=rows, fixture=sha(fixture.read_bytes()),
                  observer=sha(Path(__file__).read_bytes()))
    with args.out.open("x", encoding="utf8") as stream:
        json.dump(result, stream, allow_nan=False, separators=(",", ":"))


if __name__ == "__main__":
    main()
