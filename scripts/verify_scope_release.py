"""Reconstruct the three CHIMERA trees from portable file hashes and rollout records."""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from pathlib import Path, PurePosixPath

if __package__:
    from .verify_adapter_evidence import valid_hash
    from .verify_control_evidence import check_lease
    from .verify_dotnet_report import require
    from .verify_scope_performance import V47, V56
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from verify_adapter_evidence import valid_hash
    from verify_control_evidence import check_lease
    from verify_dotnet_report import require
    from verify_scope_performance import V47, V56

# Receipts collected before the corresponding service was restarted.
PRIOR_TREE = "e9ff6dfb513b99c88b4029c84bcab4eaaef7b38c4a0f4f372059a380d5e373d7"
NATIVE = {
    "windows": "e8511c5d424a2b2bc00f002bc936f1f8fa32afed3e9682a4cef7ae8b19e6b3bd",
    "linux": "5d351c44a41ec1dbe08102c93154b6943e3c349dd1b4dea51534fc2641592f20",
}
SUBSTRATE = "chimera_tp/platform/substrate.py"
EXTRA = "chimera_tp/platform/omega_tail_ops.py"


def fingerprint(value):
    raw = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def tree(files):
    """Match the conductor's directory-first traversal, independent of checkout order."""
    def order(name):
        path = PurePosixPath(name)
        require(path.as_posix() == name and name.startswith("chimera_tp/") and "\\" not in name
                and path.suffix == ".py" and ".." not in path.parts, "noncanonical release path")
        return path.parts[:-1], path.name

    acc = hashlib.sha256()
    for path in sorted(files, key=order):
        digest = files[path]
        require(valid_hash(digest), "file digest")
        relative = path.removeprefix("chimera_tp/")
        acc.update(f"{relative}:{digest}\n".encode())
    return acc.hexdigest()


def _standby(stage, epoch, sha, count):
    require(stage["epoch"] == epoch and stage["ok"] is True and stage["desired"] is None,
            "unexpected standby write")
    verify = stage["verify"]
    require(verify["ok"] is True and verify["epoch"] == epoch and verify["mcp_tools_count"] == 6
            and 0 < verify["ms"] < math.inf and stage["has_chimera_genesis"] is True, "standby import")
    require(verify["tree_sha256"] == stage["tree_sha256"] == sha
            and verify["py_files"] == stage["py_files"] == count, "standby tree")
    native = stage["binary_sha256"]
    preserved = stage["preserved_binary_sha256"]
    require(len(preserved) == 2 and set(stage["preserved_binaries"]) == set(preserved)
            and all(native[p] == h for p, h in preserved.items()), "native preservation")
    require(len(native) == 5 and fingerprint(native) == NATIVE["windows"], "Windows native inputs")


def check_packages(package, epoch):
    win, peer = package["windows"], package["linux"]
    require(win["epoch"] == peer["epoch"] == epoch and peer["base"] == epoch + "_common"
            and win["base_epoch"] == peer["desired"] == V56, "release ancestry")
    require(all(re.fullmatch("[0-9a-f]{40}", win[k]) for k in ("tree", "package_tree")), "Git identity")
    files, overlays, merged = package["files"], win["overrides"], win["merged"]
    catalog = "chimera_tp/omega_spine/mcp_catalog.py"
    discovery = epoch.startswith("infra_verified_catalog_")
    delta_reader = "chimera_tp/omega_spine/read_delta.py"
    require((catalog in files) is discovery and (delta_reader in files) is discovery, "deferred modules")
    require(len(files) == 355 + 2 * int(discovery) and len(overlays) == 11 and set(merged) == {SUBSTRATE}
            and SUBSTRATE not in overlays and SUBSTRATE in files, "overlay scope")
    require(win["original"] == {path: files.get(path) for path in overlays}
            and peer["base_file_hashes"] == {p: files[p] for p in overlays if p in files},
            "host edit lost")
    require(peer["unchanged_overrides"] == overlays and peer["merged"] == merged
            and peer["added"] == [EXTRA] and set(overlays) - set(files) == {EXTRA}, "host divergence")
    host = {**files, **overlays, **merged}
    require(len(host) == peer["py_files"] == len(files) + 1 and peer["shared_files"] == len(files) - 11
            and sum(files.get(k) == v for k, v in host.items()) == peer["shared_files"], "shared content")
    plain_sha, host_sha = tree(files), tree(host)
    require(plain_sha == peer["common_sha256"] and host_sha == peer["package_sha256"], "cross-node hashes")
    _standby(win["common"], peer["base"], plain_sha, len(files))
    _standby(win["host"], epoch, host_sha, len(host))
    prior = host.copy()
    delta = package["previous_delta"]
    require(not set(delta).intersection(overlays) and SUBSTRATE in delta, "unexpected runtime edit")
    if discovery:
        require(all(p in delta and delta[p] is None for p in (catalog, delta_reader)), "prior catalog")
    for path, digest in delta.items():
        require(prior.get(path) != digest, "redundant delta")
        if digest is None:
            prior.pop(path)
        else:
            prior[path] = digest
    require(tree(prior) == package["previous_sha256"] == PRIOR_TREE, "wrong rollback tree")
    require(peer["native_and_data_verified"] == len(peer["binary_sha256"]) == 8
            and fingerprint(peer["binary_sha256"]) == NATIVE["linux"], "svhome native inputs")
    require(peer["mcp_tools"] == 6 and 0 < peer["import_ms"] < math.inf
            and 0 < peer["common_import_ms"] < math.inf, "svhome standby import")
    require(peer["extracted"] == len(files) + 3 and valid_hash(peer["archive_sha256"])
            and 0 < peer["archive_bytes"] < 8 << 20, "wire transfer")
    transfer = package["transfer"]
    require((transfer["exit"], transfer["postcheck"]) in ((0, "ok"), (75, "deferred io_pressure")),
            "transfer checkpoint")
    check_lease(transfer["verified"])
    return dict(common=plain_sha, host=host_sha, prior=PRIOR_TREE, changed=sorted(delta),
                shared=peer["shared_files"], private=len(overlays), archive=peer["archive_bytes"])


def check_rollout(data, epoch, package, linux):
    before = data["before"]
    require(data["prior"] == data["rollback_epoch"] == before["epoch"] == V56
            and before["package"] == PRIOR_TREE and data["package"] == package["host"]
            and data["epoch"] == epoch, "promotion ancestry")
    require(before["pid"] == data["previous_pid"] > 0 and type(data["pid"]) is int
            and data["pid"] > 0 and data["pid"] != data["previous_pid"], "daemon replacement")
    require(data["ok"] is True and data["rolled_back"] is False and data["version"] == "18.0.0"
            and data["tools"] == before["tools"] == 6 and 0 < data["schema_bytes"] < 10796,
            "live discovery")
    require(before["at"] < data["converged_at"] <= data["at"] + .001, "promotion chronology")
    require(not before["children"] and not before["http"]["draining"]
            and 0 <= before["http"]["inflight"] <= 8, "busy rollout")
    if linux:
        require(before["receipt_epoch"] == V56 and before["receipt_pid"] == before["pid"], "Linux predecessor")
        require(data["memory"]["swap"] == 0, "live swap")
    else:
        require(before["receipt_epoch"] == V47 and before["receipt_pid"] != before["pid"],
                "missing stale Windows receipt observation")
    require(0 < data["memory"]["rss"] <= data["memory"]["peak"] < 80, "startup budget")
    audit = data["audit"]
    require(audit["clean"] is True and audit["state"] == "current" and audit["pid"] == data["pid"]
            and audit["epoch"] == epoch and audit["tree_bound"] is True
            and audit["tree_sha256"] == package["host"], "activation receipt")
    return data["pid"]


def check_suite(suite, epoch):
    check_lease(suite)
    require(suite["epoch"] == epoch and suite["python"] == "3.14.4"
            and suite["pytest"] == "9.2.0" and suite["psutil"] == "7.1.0", "guest test runtime")
    require(0 < suite["s"] < 900 and 0 < suite["maxrss_kib"] < 512 * 1024
            and suite["tests"] and suite["passed"] > 0 and suite["subtests"] >= 0
            and len(suite["skips"]) == suite["skipped"], "guest test report")
    for load, temp, available, times in suite["monitor"]:
        require(0 <= load <= 1.8 and 0 < temp < 70 and available >= 2560
                and len(times) == 3 and all(0 < t <= 150 for t in times), "test pressure")


def check_tests(data, epoch):
    totals = {}
    groups = {"xray", "http", "ts", "receipts", "agent", "graph", "tap", "obligation", "api", "streaming"}
    for kind in ("common", "host"):
        suite = data["linux"][kind]
        require(set(suite) == groups, "Linux groups")
        for name, result in suite.items():
            check_suite(result, epoch + ("_common" if kind == "common" else ""))
            main = data["linux"]["common"][name]["tests"]
            extra = ["tests/test_purity_oracle_integration.py"] if kind == "host" and name == "api" else []
            require(result["tests"] == main + extra, "different Linux test set")
        counts = {k: sum(row[k] for row in suite.values()) for k in ("passed", "skipped", "subtests")}
        reasons = sorted(line.rsplit(": ", 1)[-1] for row in suite.values() for line in row["skips"])
        expected = sorted(["Windows SDK", "Win32 Job Object", "Windows Aether governor",
                           "Windows Aether governor", "Windows work-conserving Job Object",
                           "requires a case-insensitive volume"])
        require(reasons == expected and counts["subtests"] >= 38
                and counts["passed"] >= (718 if kind == "common" else 722), "Linux coverage")
        totals[kind] = counts
    check_suite(data["linux_watcher"], epoch)
    require(data["linux_watcher"]["passed"] >= 30 and not data["linux_watcher"]["skipped"], "watcher tests")
    windows = data["windows"]
    require(set(windows) == {"verified", "dotnet", "core", "api", "modern", "resident", "sinks",
                             "integration", "network", "reports", "platform", "http"}, "Windows groups")
    tests = []
    for row in windows.values():
        require(row["exit"] == 0 and row["passed"] > 0 and row["skipped"] >= 0
                and 0 < row["s"] < 3600 and valid_hash(row["stdout_sha256"]), "Windows test evidence")
        tests.extend(row["tests"])
    require(len(tests) == len(set(tests)) and {"tests/test_release_identity.py", "tests/test_source_queries.py",
            "tests/test_dotnet_idle.py", "tests/test_dotnet_scope.py"} <= set(tests), "Windows test set")
    totals["windows"] = {k: sum(row[k] for row in windows.values()) for k in ("passed", "skipped", "subtests")}
    return totals
