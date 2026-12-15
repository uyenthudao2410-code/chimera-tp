"""Fresh, isolated xUnit execution for an attested VSTest inventory.

This lane is optional. A cold build needs a complete set of independently
indexed plain facts. Other assemblies, unknown adapters or custom settings
select ordinary VSTest before execution. Never retry a test that has started.
"""
from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .dotnet_graph import FileHashes, digest
from .dotnet_trx import EvidenceError, read_adapter

HOST_SHA256 = "90ad05c7f319f7e7b9732007b1af7fee48c7bea45c595f23bc71854674ad93b0"
HOST_FILE = "Chimera.TestHost.dll"
SDK = "10.0.102"
RUNTIME = "10.0.2"
_SDK_LIBS = (
    "Microsoft.VisualStudio.TestPlatform.ObjectModel.dll", "Microsoft.TestPlatform.CoreUtilities.dll",
    "Microsoft.TestPlatform.PlatformAbstractions.dll", "Microsoft.TestPlatform.Utilities.dll",
    "Microsoft.VisualStudio.TestPlatform.Common.dll", "vstest.console.dll",
    "Extensions/Microsoft.VisualStudio.TestPlatform.Extensions.Trx.TestLogger.dll",
)
_SDK_HASH = "1c6b8149aed2fd3b6f0a865707796d8dda4076475b40db4c276f40e96cc8bdda"
_DRIVER_HASH = "611f9a641f9b1d6da5addd639129d3c8a13285b1c30dcb03a9343172c10f7372"
_CLR_HASH = "ae97f4a37d0dbd781639c69bf0960f48b53b8a81ba71076460d8f80388334ff8"
# Sorted name/content pairs of all non-project DLLs, including the NuGet
# adapter, xUnit execution, testhost and TestPlatform dependencies.
_PACKAGES_HASH = "5e316d6f1b078a14443d5156fab07635a34c3188bfc9b49848d40df8f797d63d"
_CONFIG_HASH = "f0c3aeb0de8768c419a86c1dc92e79d302ce70a018d1a86de3efb13bd0f00a4c"
_PACKAGES = (("microsoft.net.test.sdk", "17.14.1"), ("xunit", "2.9.3"), ("xunit.runner.visualstudio", "3.1.4"))
_EVENT = re.compile(r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\t(Passed|Failed|Skipped)")
_COMPLETE = re.compile(r"Chimera adapter complete (\d+) (\d+)")


def host_path():
    return Path.home() / ".chimera" / "toolchains" / ("dotnet-xunit-" + HOST_SHA256[:16]) / HOST_FILE


def _default_settings(assembly):
    configs = {assembly.with_suffix(".runtimeconfig.json"), assembly.with_suffix(".deps.json")}
    for path in assembly.parent.iterdir():
        if path.suffix.lower() in (".json", ".config", ".runsettings") and path not in configs:
            return False
    return True


@dataclass(frozen=True)
class Plan:
    host: Path
    sdk: Path
    assemblies: dict[str, Path]

    def current(self):
        """Re-read the runner's own dependencies at both transaction boundaries."""
        try:
            hashes = FileHashes()
            root = self.sdk.parents[1]
            shared = root / "shared" / "Microsoft.NETCore.App"
            if (set(self.host.parent.iterdir()) != {self.host} or hashes(self.host) != HOST_SHA256
                    or hashes(root / "dotnet.exe") != _DRIVER_HASH
                    or max(int(p.name.split(".")[2]) for p in shared.glob("10.0.*")) != 2
                    or hashes(shared / RUNTIME / "coreclr.dll") != _CLR_HASH):
                return False
            sdk = digest(sorted((name, hashes(self.sdk / name)) for name in _SDK_LIBS))
            return sdk == _SDK_HASH and all(_default_settings(path) for path in self.assemblies.values())
        except (OSError, ValueError, RuntimeError):
            return False


def select(sdk, graph, proof, assemblies, *, declared=None):
    if declared is not None:
        if (proof.inventory or declared.keys() != assemblies.keys()
                or not all(isinstance(cases, frozenset) and cases for cases in declared.values())):
            return None
    elif not proof.inventory.keys() >= assemblies.keys():
        return None
    if (sdk.name != SDK or graph.framework != "net10.0" or not assemblies
            or os.environ.get("CHIMERA_DOTNET_ADAPTER") == "0"):
        return None
    if any(name.upper().startswith(("VSTEST", "XUNIT_", "COMPLUS_", "DOTNET_ROLL_FORWARD",
                                    "DOTNET_STARTUP_HOOKS", "DOTNET_ADDITIONAL_DEPS", "DOTNET_SHARED_STORE"))
           for name in os.environ):
        return None
    for test, assembly in assemblies.items():
        project = graph.projects[Path(test).stem]
        if project.packages != _PACKAGES or proof.files.get(assembly.with_suffix(".runtimeconfig.json")) != _CONFIG_HASH:
            return None
        projects = {assembly.name}
        for dep in project.dependencies:
            if graph.projects[dep].packages:
                return None
            projects.add(proof.products[dep].target.name)
        packages = sorted((path.name, sha) for path, sha in proof.files.items()
                          if path.parent == assembly.parent and path.suffix.lower() == ".dll"
                          and path.name not in projects)
        if digest(packages) != _PACKAGES_HASH:
            return None
    plan = Plan(host_path(), sdk, assemblies)
    return plan if plan.current() else None


def _events(directory, run):
    pid = run.get("pid")
    rc = run.get("exit_code")
    cage = run.get("caged") or {}
    if (rc not in (0, 1) or run.get("ok") is not (rc == 0) or not pid or run.get("singleflight_hit")
            or not cage.get("job_attached") or cage.get("pid") != pid):
        raise EvidenceError("inconsistent or uncaged test process")
    matches = [match for line in run["stdout"].splitlines() if (match := _COMPLETE.fullmatch(line))]
    if len(matches) != 1 or matches[0][1] != str(pid):
        raise EvidenceError("missing or duplicate adapter completion")
    path = directory / "adapter.events"
    events = {}
    try:
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 512 << 10:
            raise EvidenceError("unexpected adapter event file")
        with path.open("r", encoding="ascii") as stream:
            for row in stream:
                match = _EVENT.fullmatch(row.removesuffix("\n"))
                if not match or match[1] in events or len(events) >= 8192:
                    raise EvidenceError("missing, invalid or duplicate adapter event")
                events[match[1]] = "NotExecuted" if match[2] == "Skipped" else match[2]
    except (OSError, UnicodeError) as exc:
        raise EvidenceError("unreadable adapter events") from exc
    if not events or matches[0][2] != str(len(events)):
        raise EvidenceError("adapter event count mismatch")
    return events


def execute(plan, spawn, exe, inventory, info, result, *, declared=None):
    """Run in parallel under one caller deadline, without reusing a test process."""
    from concurrent.futures import ThreadPoolExecutor

    from .dotnet_build import VerificationError

    with tempfile.TemporaryDirectory(prefix="chimera-adapter-") as tmp:
        def invoke(item):
            idx, assembly = item
            directory = Path(tmp) / str(idx)
            directory.mkdir()
            argv = [exe, "exec", "--fx-version", RUNTIME, "--runtimeconfig",
                    str(assembly.with_suffix(".runtimeconfig.json")), str(plan.host),
                    str(assembly), str(plan.sdk), str(directory)]
            return directory, spawn(argv)

        with ThreadPoolExecutor(max_workers=min(4, len(plan.assemblies)), thread_name_prefix="xunit") as pool:
            runs = list(pool.map(invoke, enumerate(plan.assemblies.values())))
        info["test_pids"] = [run.get("pid") for _, run in runs]
        result["stdout"] = "\n".join(str(run.get("stdout") or "") for _, run in runs)[-4000:]
        result["stderr"] = "\n".join(str(run.get("stderr") or "") for _, run in runs)[-2000:]
        if any(run.get("timed_out") for _, run in runs):
            raise VerificationError("timeout", "test")
        suites = {}
        observed = dict(inventory)
        for (test, assembly), (directory, run) in zip(plan.assemblies.items(), runs, strict=True):
            events = _events(directory, run)
            cases = declared[test] if declared is not None else None
            suites[test] = read_adapter(directory, test, assembly, run["exit_code"], events, observed,
                                        declared=cases)
        if declared is not None:
            # No partial inventory escapes if one of the independent hosts fails.
            inventory.update(observed)
        return suites
