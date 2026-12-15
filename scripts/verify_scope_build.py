"""Bind the publication to the tested Git tree, native inputs, wheel and both QA runs."""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.verify_adapter_evidence import valid_hash
from scripts.verify_control_evidence import check_lease
from scripts.verify_dotnet_report import check_admission, require
from scripts.verify_scope_performance import FIXTURE
from scripts.verify_scope_release import check_packages, check_tests, fingerprint

PARENT = "0d62e9345f19ee3e7c5637eb71275d7c0ef9a36d"
TREE = "202c63f9542a4ffd1805e91d8b4a74ae33c33383"
PYTHON_TREE = "7a9b283d8d4e50f6cb5d957fa23929a6a07220b9"
WATCHER = "ae50f1276c17e6bab2156389c371d65a26690f091e351d07c8337b19648cb3c3"
RUST = "a43e7ee6d055215471228fd4a9463940a0c66129f4edef0c604e14130cec6489"
HOST = "e5cb2327b8be04a28197f57019749bc33ee9a77b3582f282b87e297420c54892"
WHEEL = "e3bddf8a986f6ad57e114bea4b85256d35837f14e84709d27846cc8a193f0420"
COMMON = "2038644a863a1659bb692bf78462ebee5981abddeff17641eac2fa0e2689c98e"
SERVICE = "3ad934c6f59a1178ba3b0875ee10c9fd71fc3b1ca3e17d48fcdeb457c8348bf5"
ARCHIVE = "68fc97e7c92ac9ddb740164dad2b3f4f774a14e68d1efc84ba9c5b79e754e76f"
OBSERVER = "fa0fcc970b034e57dac252b2ea004d5fd3973a2071478857263bb4fd60f633ab"
OLD_WATCHER = "5ab3db31ae1c03cf9e27215ced5dc820f701571065d4b495ee3ec665da2cbc8f"
SOURCES = "331d261353f5509b88d293927da46da9942a111e7068352c25ca33e255fc6c1d"
SCOPE = "c558b6b06d2482838f0cc51fe63f17101f1b86d8aa18163029da003b6e1e4bd6"
GATE = "4555a19b9ddd30fbe62488a4a6af4a56589b66c2254f354b53f7299f5f5fe803"
GIT_SOURCES = "486644df5c951351fa9cffae50b40d669a1e3060bc8179c01851383852158728"
CRLF_PATHS = "20cc6435c0e79f40e13a4da0c381fc36293856cac011dd00282781c6d83ad575"
BRANCH = "codex/workstation-integration-20261127"
EPOCH = "infra_verified_catalog_20261215_v60a"
REQUIRED = {
    "test_dotnet_incremental", "test_dotnet_adapter", "test_dotnet_trx",
    "test_source_queries", "test_dotnet_scope", "test_dotnet_idle", "test_release_identity",
    "test_node_tap", "test_control_activity", "test_verification_tree", "test_mcp_catalog",
    "test_s10_hyper_retrieval", "test_wave7a_read_dedup_json_digest_and_ram",
    "test_wave5_blob_guard_and_antispill", "test_typescript_gate", "test_verification_obligations",
}


def check_git(identity, package):
    """Optional audit against a local checkout containing the published commit and parent."""
    def git(*args):
        return subprocess.check_output(
            ["git", *args], cwd=Path(__file__).resolve().parents[1], timeout=60,
        )

    head = identity["commit"]
    require(re.fullmatch(r"[0-9a-f]{40}", head), "commit format")
    actual = git("show", "-s", "--format=%P %T", head).decode().split()
    require(actual == [PARENT, TREE], "wrong publication")
    require(git("rev-parse", head + ":chimera_tp").decode().strip() == PYTHON_TREE, "Git package")
    paths = git("diff", "--name-only", PARENT, head).decode().splitlines()
    require(sorted(paths) == identity["paths"], "committed paths")
    # Verify the exact bytes of each blob. Reading the worktree here would mix
    # in machine-local overlays and Git line-ending transformations.
    sources = {**package["files"], **identity["git_sources"]}
    crlf = set(identity["export_crlf"])
    request = "".join(head + ":" + path + "\n" for path in sources)
    raw = subprocess.check_output(["git", "cat-file", "--batch"], input=request.encode(),
                                  cwd=Path(__file__).resolve().parents[1], timeout=60)
    offset = 0
    for path, digest in sources.items():
        end = raw.index(b"\n", offset)
        _, kind, size = raw[offset:end].split()
        offset = end + 1
        content = raw[offset:offset + int(size)]
        require(kind == b"blob" and hashlib.sha256(content).hexdigest() == digest,
                "unmatched Git blob " + path)
        if path in crlf:
            require(b"\r" not in content and hashlib.sha256(content.replace(b"\n", b"\r\n")).hexdigest()
                    == identity["sources"][path], "unknown export conversion " + path)
        require(raw[offset + int(size)] == 10, "invalid Git batch delimiter")
        offset += int(size) + 1
    require(offset == len(raw), "extra Git blob")


def check_source_bytes(identity, package):
    """Git and QA hashes are separate. Every package module is byte-identical on disk."""
    source = identity["sources"]
    blobs = identity["git_sources"]
    converted = identity["export_crlf"]
    require(blobs.keys() == source.keys() and not source.keys() & package["files"].keys()
            and fingerprint(blobs) == GIT_SOURCES and fingerprint(source) == SOURCES,
            "unmatched Git or QA bytes")
    require(len(converted) == 37 and fingerprint(converted) == CRLF_PATHS
            and converted == sorted(p for p in source if blobs[p] != source[p]), "export conversions")


def check_identity(identity, package, epoch):
    require(epoch == EPOCH and identity["parent"] == PARENT and identity["branch"] == BRANCH, "ancestry")
    require(identity["tree"] == package["windows"]["tree"] == TREE and
            identity["package_tree"] == package["windows"]["package_tree"] == PYTHON_TREE,
            "release tree did not come from the QA export")
    head = identity["commit"]
    require(re.fullmatch("[a-f0-9]{40}", head) and head != PARENT, "code commit")
    require(identity["remote"] == head and set(identity["nodes"]) == {"windows", "linux"}, "remote ref")
    paths = identity["paths"]
    require(len(paths) == 81 and sorted(set(paths)) == paths and fingerprint(paths) == SCOPE
            and ".gitattributes" in paths
            and "native/chimera_testhost/Program.cs" in paths, "scope")
    for node, records in identity["nodes"].items():
        windows = node == "windows"
        pre, post = records["initial"], records["synced"]
        require(pre["head"] == PARENT and post["head"] == head and post["tree"] == TREE
                and pre["tree"] == "a3817a9ecbaa1caa1eff3dabf44ab2d34576c7d4"
                and pre["package_tree"] == "abab583104a3cd5237cf0ea6086f6f1313c4160d"
                and pre["watcher"] == (WATCHER if windows else OLD_WATCHER)
                and post["package_tree"] == PYTHON_TREE and post["watcher"] == WATCHER
                and pre["branch"] == post["branch"] == BRANCH, "node Git identity")
        if windows:
            # Four unrelated local edits appeared during the long test run.
            # Keep that initial observation, then compare the two readings
            # bracketing the actual Git operations against each other.
            initial = records["before_tests"]
            require({**initial, "private_count": 9, "untracked_count": 3,
                     "private_sha256": "e48a6b84388b2bca4a6f03790066483260eb53de898b7a4b87f94c9ce31491d3",
                     "untracked_sha256": "1ee84b6d9007bac3726d219eadcc5dd29eb3de7ddc955348945ff9ac74b2059e"}
                    == pre and initial["private_count"] == 7 and initial["untracked_count"] == 1
                    and initial["private_sha256"] == "c4c48ad6fc5d46ed0a03a5dacaa82bd94a64b47568f7fbb7087e016eea7bbc92"
                    and initial["untracked_sha256"] == "f798e021afa324f9d81dba0304b284092cb805ccc1d93cea678e2c599a279b16",
                    "local scope drift before commit")
        require(pre["private_sha256"] == post["private_sha256"] and valid_hash(post["private_sha256"])
                and pre["private_count"] == post["private_count"] == (9 if windows else 4)
                and pre["untracked_sha256"] == post["untracked_sha256"] and valid_hash(post["untracked_sha256"])
                and pre["untracked_count"] == post["untracked_count"] == (3 if windows else 11)
                and pre["staged"] == post["staged"] == post["work"] == 0
                and pre["work"] == (81 if windows else 0), "local work was changed")
        if not windows:
            require(post["changed"] == len(paths), "unexpected fast-forward")
    sources = identity["sources"]
    require(sources["scripts/measure_polyglot_verification.py"] == FIXTURE
            and sources["native/chimera_testhost/Program.cs"] == HOST
            and sources["native/chimera_hook_rs/chimera_hook.rs"] == RUST
            and sources["scripts/chimera_release_watcher.py"] == WATCHER, "fixtures")
    require(sorted(name for name in paths if name not in package["files"]) ==
            sorted(set(sources) - {"scripts/measure_polyglot_verification.py",
                                   "native/chimera_hook_rs/chimera_hook.rs"}), "source coverage")
    check_source_bytes(identity, package)


def check_compilation(build, identity, package, summary):
    check_source_bytes(identity, package)
    wheel, native = build["wheel"], build["native"]
    binaries = package["windows"]["host"]["binary_sha256"]
    require(wheel["tree"] == native["tree"] == identity["tree"] and
            wheel["common_sha256"] == summary["common"], "build ancestry")
    require(wheel["name"] == "chimera_tp-18.0.0-py3-none-any.whl" and wheel["python"] == "3.11.7"
            and wheel["size"] == 2755959 and wheel["sha256"] == WHEEL and wheel["records"] == 366
            and wheel["python_files"] == len(package["files"]) == 357 and wheel["compiled"] == 358
            and wheel["forbidden"] == [] and wheel["seconds"] > 0 and valid_hash(wheel["record_sha256"]),
            "wheel coverage")
    require(wheel["data"] == {p: h for p, h in binaries.items() if p.endswith((".targets", ".ptx"))}
            and wheel["entry_sha256"] == binaries["chimera_genesis.py"], "wheel package data")
    require(native["source"] == RUST and native["rustc"].startswith("rustc 1.92.0 ")
            and native["bytes"] == 196608 and native["sha256"] == OBSERVER
            and native["dll"] == binaries["chimera_tp/_chimera_core.dll"]
            and wheel["exit"] == native["exit"] == 0, "native build")
    gate = build["gate"]
    require(gate["ok"] is True and gate["cache_hit"] is gate["time_travel_hit"] is False
            and gate["jobs_total"] == gate["jobs_ok"] == len(gate["results"]) == len(gate["argv"]) == 3
            and gate["jobs_skipped"] == gate["jobs_failed"] == 0 and fingerprint(gate["argv"]) == GATE
            and gate["waves"] == [["lint", "compile"], ["focused"]], "MCP DAG")
    jobs = {}
    for job, result in zip(gate["argv"], gate["results"], strict=True):
        require(result["id"] == job["id"] and result["ok"] is True and result["rc"] == 0
                and result["skipped"] is result["timed_out"] is False
                and result["error"] is None and result["elapsed_ms"] > 0, "MCP job")
        jobs[result["id"]] = (job["argv"], result["preview"])
    sources = [p for p in identity["paths"] if p.endswith(".py")]
    lint, compile_job, focus = jobs["lint"], jobs["compile"], jobs["focused"]
    require(lint[0][:2] == ["ruff", "check"] and sorted(lint[0][2:]) == sources
            and "All checks passed!" in lint[1], "lint")
    require(compile_job[0][:3] == ["python", "-B", "-c"] and sorted(compile_job[0][4:]) == sources
            and compile_job[1].strip() == f"compiled {len(sources)}", "compilation")
    require(focus[0][:4] == ["python", "-B", "-m", "pytest"]
            and {p for p in focus[0] if p.endswith(".py")} == {f"tests/{k}.py" for k in REQUIRED},
            "focused coverage")
    passed = re.search(r"\b(\d+) passed\b", focus[1])
    require(passed and int(passed[1]) == 449 and "2 skipped" in focus[1], "focused tests")
    return dict(python=len(sources), focused=int(passed[1]), wheel=wheel["sha256"],
                records=wheel["records"], native=native["sha256"], converted=len(identity["export_crlf"]),
                blobs=len(package["files"]) + len(identity["git_sources"]))


def check_build(data, epoch):
    package, identity = data["package"], data["identity"]
    check_identity(identity, package, epoch)
    summary = check_packages(package, epoch)
    require(summary["common"] == COMMON and summary["host"] == SERVICE
            and package["linux"]["archive_sha256"] == ARCHIVE, "different release bytes")
    transfer = data["transfer"]
    prior, recheck = data["prior_transfer"], data["prior_recheck"]
    require(prior["exit"] == recheck["exit"] == 75 and prior["reason"] == "io_pressure"
            and prior["last"]["psi"]["io"] >= 5 and recheck["postcheck"] == "deferred io_pressure"
            and prior["linux"]["epoch"] == "infra_verified_catalog_20261215_v59b"
            and recheck["verified"]["admitted"]["psi"]["io"] < 5, "deferred I/O check")
    check_admission(prior["admitted"], True)
    check_lease(recheck["verified"])
    check_lease(transfer)
    require(transfer["exit"] == package["transfer"]["exit"] == 0, "new transfer incomplete")
    require(transfer["transfer"] == {k: package["linux"][k] for k in ("archive_bytes", "archive_sha256",
                                                                       "extracted")}, "archive receipt")
    require(transfer["linux"]["package_sha256"] == summary["host"], "standby recheck")
    totals = check_tests(data["tests"], epoch)
    require(totals["windows"] == dict(passed=1227, skipped=26, subtests=112), "Windows test totals")
    for kind in ("common", "host"):
        require(totals[kind]["passed"] == (803 if kind == "common" else 807), "Linux test coverage")
        require("tests/test_mcp_catalog.py" in data["tests"]["linux"][kind]["http"]["tests"],
                "catalog tests")
    require("tests/test_mcp_catalog.py" in data["tests"]["windows"]["http"]["tests"], "Windows catalog")
    return dict(packages=summary, tests=totals, build=check_compilation(data, identity, package, summary),
                scope=fingerprint(identity["paths"]))
