"""Negative controls for the first build. No test result cache or installed .NET needed."""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as xml

import pytest

from chimera_tp.omega_spine import dotnet_adapter as adapter
from chimera_tp.omega_spine import dotnet_facts as facts
from chimera_tp.omega_spine import dotnet_trx as trx
from chimera_tp.omega_spine.dotnet_build import VerificationError
from chimera_tp.omega_spine.dotnet_graph import InvalidBuild

ASSEMBLY = "a" * 64
SUITE = "Suite/Suite.csproj"
CASES = frozenset({"Example.Arithmetic.Add", "Example.Arithmetic.Subtract"})
FACT_LIST = b"Example.Arithmetic.Add\nExample.Arithmetic.Subtract\n"
HEADER = ("CHIMERA-FACTS-1\t" + ASSEMBLY + "\t2\n").encode("ascii")
INDEX = HEADER + FACT_LIST
FIRST = "02ca784f-fcce-4cf2-bc07-c5fd4bb980de"
SECOND = "43d0a4bf-46f3-4e42-971d-ef36fb346a75"


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    proof = tmp_path / "proof"
    proof.mkdir()
    sdk = tmp_path / adapter.SDK
    sdk.mkdir()
    reader = tmp_path / facts.TASK_FILE
    reader.write_bytes(b"indexed")
    host = tmp_path / adapter.HOST_FILE
    host.write_bytes(b"host")
    framework = sdk / "Microsoft.Build.Framework.dll"
    framework.write_bytes(b"test framework")
    monkeypatch.setattr(facts, "task_path", lambda: reader)
    monkeypatch.setattr(adapter, "host_path", lambda: host)
    monkeypatch.setattr(facts, "TASK_SHA256", sha(reader.read_bytes()))
    monkeypatch.setattr(facts, "_FRAMEWORK_HASH", sha(framework.read_bytes()))
    monkeypatch.setenv("CHIMERA_DOTNET_ADAPTER", "1")
    monkeypatch.setenv("CHIMERA_DOTNET_FACTS", "1")
    graph = SimpleNamespace(framework="net10.0", tests=[SUITE],
                            projects={"Suite": SimpleNamespace(packages=adapter._PACKAGES)})
    dll = tmp_path / "Suite.dll"
    products = SimpleNamespace(files={dll: ASSEMBLY}, assemblies=lambda g: {SUITE: dll})
    return SimpleNamespace(folder=proof, sdk=sdk, graph=graph, reader=reader,
                           host=host, framework=framework, products=products, dll=dll)


@pytest.mark.parametrize("fault", [
    "disabled", "adapter_disabled", "missing_reader", "host", "size", "reader_hash", "framework_hash",
    "empty", "many", "framework", "packages", "sdk",
])
def test_unsupported_inputs_leave_no_msbuild_extension(setup, monkeypatch, fault):
    p = setup
    if fault == "disabled":
        monkeypatch.setenv("CHIMERA_DOTNET_FACTS", "0")
    elif fault == "adapter_disabled":
        monkeypatch.setenv("CHIMERA_DOTNET_ADAPTER", "0")
    elif fault == "missing_reader":
        p.reader.rename(p.reader.with_suffix(".away"))
    elif fault == "host":
        p.host.rename(p.host.with_suffix(".away"))
    elif fault == "size":
        p.reader.write_bytes(b"x" * (128 * 1024 + 1))
    elif fault == "reader_hash":
        p.reader.write_bytes(b"changed")
    elif fault == "framework_hash":
        p.framework.write_bytes(b"other assembly")
    elif fault == "empty":
        p.graph.tests = []
    elif fault == "many":
        p.graph.tests *= 5
    elif fault == "framework":
        p.graph.framework = "net8.0"
    elif fault == "packages":
        p.graph.projects["Suite"].packages = ()
    elif fault == "sdk":
        p.sdk = p.sdk.with_name("10.0.103")
    assert not facts.prepare(p.sdk, p.graph, p.folder)
    assert not list(p.folder.iterdir())


def test_supported_first_build_needs_no_environment_opt_in(setup, monkeypatch):
    monkeypatch.delenv("CHIMERA_DOTNET_ADAPTER", raising=False)
    monkeypatch.delenv("CHIMERA_DOTNET_FACTS", raising=False)
    assert facts.prepare(setup.sdk, setup.graph, setup.folder)
    copy = setup.folder / facts.TASK_FILE
    assert not copy.samefile(setup.reader)
    assert sha(copy.read_bytes()) == facts.TASK_SHA256


@pytest.mark.parametrize("bad", [
    b"", INDEX[:-1], INDEX + b"\n", INDEX.replace(b"FACTS-1", b"FACTS-2"),
    INDEX.replace(b"a" * 64, b"b" * 64), INDEX.replace(b"\t2", b"\t1"),
    INDEX.replace(b"\t2", b"\t0"), INDEX.replace(b"\t2", b"\t02"),
    INDEX.replace(b"Add", b"Subtract"), INDEX.replace(b"Add", b"Zulu"),
    INDEX.replace(b"Add", b"1Add"), INDEX.replace(b"Add", b"Add(...)"),
    INDEX.replace(b"Add", b"Add\xff"), INDEX.replace(b"Add", b"Add\r"),
    INDEX.replace(b"Add", b".Add"), INDEX.replace(b"Add", b"A" * 512),
    HEADER + b"x" * (512 * 1024), HEADER + FACT_LIST * 4097,
    INDEX.replace(b"Example.Arithmetic.Add", b"Add"),
], ids=["empty", "no_newline", "tail", "version", "wrong_sha", "count", "zero", "leading_zero",
        "duplicate", "order", "digit", "signature", "non_ascii", "cr", "dot", "long_name",
        "oversized", "many_cases", "missing_owner"])
def test_reject_corrupt_or_misbound_index(tmp_path, bad):
    path = tmp_path / "Suite.facts"
    path.write_bytes(bad)
    with pytest.raises(InvalidBuild):
        facts._read(path, ASSEMBLY, sha(bad))


@pytest.mark.parametrize("fault", [
    "valid", "incomplete", "task", "framework", "unattested", "missing", "wrong",
    "unsupported", "contradiction", "no_status", "bad_status", "tampered",
])
def test_index_joins_every_selected_assembly_without_partial_inventory(setup, fault):
    p = setup
    assert facts.prepare(p.sdk, p.graph, p.folder)
    task = p.folder / facts.TASK_FILE
    assert not task.samefile(p.reader) and task.read_bytes() == p.reader.read_bytes()
    if fault not in {"missing", "unsupported"}:
        content = INDEX if fault != "tampered" else INDEX.replace(b"Add", b"Div")
        (p.folder / "Suite.facts").write_bytes(content)
    if fault != "no_status":
        status = "unsupported" if fault in {"unsupported", "contradiction"} else sha(INDEX)
        if fault == "bad_status":
            status += "\nunsupported"
        (p.folder / "Suite.fact-receipt").write_bytes(b"\xef\xbb\xbf" + status.encode() + b"\r\n")
    if fault == "incomplete":
        p.graph.tests.append("More/More.csproj")
    elif fault == "task":
        task.write_bytes(b"changed")
    elif fault == "framework":
        p.framework.write_bytes(b"changed")
    elif fault == "unattested":
        p.products.files.clear()
    elif fault == "wrong":
        p.products.files[p.dll] = "b" * 64
    if fault in {"missing", "no_status"}:
        with pytest.raises(FileNotFoundError):
            facts.collect(p.folder, p.sdk, p.graph, p.products)
    elif fault in {"task", "framework", "unattested", "wrong", "contradiction", "bad_status", "tampered"}:
        with pytest.raises(InvalidBuild):
            facts.collect(p.folder, p.sdk, p.graph, p.products)
    else:
        observed = facts.collect(p.folder, p.sdk, p.graph, p.products)
        assert observed == ({SUITE: CASES} if fault == "valid" else None)


def write_results(directory, dll, fault=""):
    """Build both independent streams, including a consistent but shortened pair."""
    root = xml.Element("TestRun")
    definitions = xml.SubElement(root, "TestDefinitions")
    results = xml.SubElement(root, "Results")
    entries = xml.SubElement(root, "TestEntries")
    events = {}
    for key, method in ((FIRST, "Add"), (SECOND, "Subtract")):
        if key == SECOND and fault == "both_short":
            continue
        if key == SECOND and fault in {"repeat", "different"}:
            method = "Add" if fault == "repeat" else "Multiply"
        execution = "run-" + key
        status = "NotExecuted" if fault == "skip" and key == SECOND else "Passed"
        full = "Example.Arithmetic." + method
        case = xml.SubElement(definitions, "UnitTest", id=key, name=full, storage=str(dll))
        xml.SubElement(case, "Execution", id="other" if fault == "execution" else execution)
        xml.SubElement(case, "TestMethod", codeBase=str(dll), className="Example.Arithmetic", name=method,
                       adapterTypeName="unknown" if fault == "adapter" else "executor://xunit/VsTestRunner3/netcore/")
        xml.SubElement(results, "UnitTestResult", testId=key, executionId=execution, outcome=status)
        xml.SubElement(entries, "TestEntry", testId=key, executionId=execution)
        events[key] = status
    passed = sum(status == "Passed" for status in events.values())
    summary = xml.SubElement(root, "ResultSummary", outcome="Completed")
    xml.SubElement(summary, "Counters", total=str(len(events)), passed=str(passed), failed="0",
                   executed=str(passed), notExecuted=str(len(events) - passed))
    if fault != "no_trx":
        xml.ElementTree(root).write(directory / "report.trx", encoding="utf-8")
    if fault == "ledger":
        events.pop(SECOND)
    return events


@pytest.mark.parametrize("fault", [
    "no_trx", "ledger", "both_short", "skip", "repeat", "different", "execution", "adapter", "seeded",
])
def test_correct_counts_and_consistent_short_ledgers_cannot_override_compiled_facts(tmp_path, fault):
    dll = tmp_path / "Suite.dll"
    events = write_results(tmp_path, dll, fault)
    inventory = {SUITE: "existing"} if fault == "seeded" else {}
    previous = inventory.copy()
    with pytest.raises(trx.EvidenceError):
        trx.read_adapter(tmp_path, SUITE, dll, 0, events, inventory, declared=CASES)
    assert inventory == previous


@pytest.mark.parametrize("fault", ["", "timeout", "both_short", "no_trx"])
def test_two_hosts_publish_membership_only_after_every_ledger_is_complete(tmp_path, fault):
    assemblies = {SUITE: tmp_path / "Suite.dll", "More": tmp_path / "More.dll"}
    plan = adapter.Plan(tmp_path / "Host.dll", tmp_path, assemblies)
    inventory = {}
    invoked = []

    def spawn(argv):
        dll = Path(argv[-3])
        directory = Path(argv[-1])
        invoked.append(dll)
        first = dll == assemblies[SUITE]
        pid = 505 if first else 506
        events = write_results(directory, dll, "" if first else fault)
        ledger = "".join(f"{key}\t{value}\n" for key, value in events.items())
        (directory / "adapter.events").write_text(ledger, encoding="ascii")
        return dict(ok=True, exit_code=0, pid=pid, caged=dict(pid=pid, job_attached=True),
                    stdout=f"Chimera adapter complete {pid} {len(events)}\n",
                    timed_out=not first and fault == "timeout")

    args = plan, spawn, "dotnet", inventory, {}, {}
    declared = dict.fromkeys(assemblies, CASES)
    if fault:
        with pytest.raises(VerificationError if fault == "timeout" else trx.EvidenceError):
            adapter.execute(*args, declared=declared)
        assert not inventory
    else:
        result = adapter.execute(*args, declared=declared)
        assert all(row["passed"] == 2 for row in result.values())
        assert inventory == dict.fromkeys(assemblies, trx._inventory({FIRST: "Passed", SECOND: "Passed"}))
    assert sorted(invoked) == sorted(assemblies.values())
