"""Compare two agent_cycle inspection plans without touching a live daemon.

Run from the source tree with python -B scripts/measure_context_harness.py.
Only selected paths, counts and hashes are printed, never file contents.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "chimera_tp/omega_spine/"
CASES = (
    ("agent_cycle", "python_impact", "agent_trials", "polyglot_impact"),
    ("context_harness", "agent_cycle", "mcp_catalog", "nano_tournament"),
    ("context_harness", "nano_guard", "agent_trials", "source_revisions"),
    ("context_harness",),
)


def inspect(server, repo, changed, refine):
    request = dict(repo=str(repo), action="agent_cycle", goal="inspect",
                   conversation_id="local-context-measurement", changed_files=changed,
                   test_limit=24)
    if refine:
        request["intent"] = "refine_context"
    start = time.perf_counter_ns()
    result = server.call_tool("chimera_hive_cortex", request)
    elapsed_ns = time.perf_counter_ns() - start
    if not result.get("ok") or result.get("resumed") or result.get("verify"):
        raise RuntimeError(result.get("error", "unexpected inspection result"))

    # Pin the actual graph inputs used by each arm, including files it didn't read.
    state = server._cycle_contexts[result["context_id"]]
    plan = result["plan"]
    snapshot = [changed, state["hashes"], plan["tests"], plan["evidence"], plan["warnings"]]
    fingerprint = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    heads = [item["path"] for item in result["context"]]
    if not len(set(heads)) == len(heads) == result["files_read"] <= 4:
        raise RuntimeError("invalid read budget")

    # Independent of the planner. No previous token means the heads returned
    # by this call must account for every single file in a credited chain.
    covered = set()
    for row in plan["evidence"]:
        chain = row["path"]
        if (row["reason"] in {"imports", "project_reference"} and row["hops"] > 0
                and len(chain) == row["hops"] + 1 and chain[0] in changed
                and chain[-1] == row["test"] and all(name in heads for name in chain)):
            covered.add(tuple(chain))
    return dict(snapshot=fingerprint, env=state["env"], heads=heads, covered=covered,
                elapsed_ns=elapsed_ns,
                warnings=plan["warnings"], tests=len(plan["tests"]), matched=plan["matched"],
                report=result["evidence"].get("context_harness"))


def compare(server, repo, changed, reverse=False):
    runs = {b: inspect(server, repo, changed, b) for b in ([True, False] if reverse else [False, True])}
    a, b = runs[False], runs[True]
    if a["snapshot"] != b["snapshot"] or a["env"] != b["env"]:
        raise RuntimeError("inputs changed during comparison")
    proof = b["report"]
    if not proof or not proof["delivered"] or proof["learned"] or proof["promoted"]:
        raise RuntimeError("unexpected experiment state")
    if not a["covered"] <= b["covered"] or len(a["heads"]) != len(b["heads"]):
        raise RuntimeError("lost a path or changed the read budget")
    if proof["baseline"] is not None and (
        proof["baseline"] != len(a["covered"]) or proof["composed"] != len(b["covered"])
    ):
        raise RuntimeError("reported coverage does not match the returned context")
    return dict(changed=changed, snapshot=a["snapshot"], warnings=a["warnings"],
                tests=a["tests"], matched=a["matched"], baseline=a["heads"], refined=b["heads"],
                covered=[len(a["covered"]), len(b["covered"])], decision=proof,
                elapsed_ns=[a["elapsed_ns"], b["elapsed_ns"]])


def paired_sample(server, repo, changed, count, reverse):
    from chimera_tp.platform.frontier.ouroboros.shadow import _summary

    warmup = compare(server, repo, changed, reverse)
    warmup.pop("elapsed_ns")
    rows = []
    for i in range(count):
        pair = compare(server, repo, changed, reverse ^ bool(i % 2))
        rows.append(pair.pop("elapsed_ns"))
        if pair != warmup:
            raise RuntimeError("the graph, policy or selection changed between pairs")
    return dict(**warmup, first="BA" if reverse else "AB", timing=_summary(rows))


def verify_report(envelope, pinned):
    from nacl.signing import VerifyKey
    from chimera_tp.platform.frontier.ouroboros.fleet import _canonical
    from chimera_tp.platform.frontier.ouroboros.shadow import _summary

    if set(envelope) != {"ok", "verify_key", "signature", "payload"} or (
        envelope["ok"] is not True or envelope["verify_key"] != pinned
    ):
        raise ValueError("unexpected envelope or signing key")
    body = envelope["payload"]
    VerifyKey(bytes.fromhex(pinned)).verify(_canonical(body), bytes.fromhex(envelope["signature"]))
    if (body["schema"] != "chimera.context.shadow.v1" or body["stage"] != "shadow"
            or body["auto_activated"] is not False or not body["pairs"]):
        raise ValueError("invalid signed context report")
    for pair in body["pairs"]:
        timing = pair["timing"]
        proof = pair["decision"]
        if (_summary(timing["samples_ns"]) != timing or not proof["delivered"]
                or proof["learned"] or proof["promoted"]
                or len(pair["baseline"]) != len(pair["refined"]) or len(pair["refined"]) > 4
                or pair["covered"][0] > pair["covered"][1]
                or (proof["baseline"] is not None
                    and pair["covered"] != [proof["baseline"], proof["composed"]])):
            raise ValueError("invalid paired observations")
    return {"ok": True, "cases": len(body["pairs"]), "version": body["chimera_tp"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("files", nargs="*", help="Repository-relative changed paths for one comparison")
    parser.add_argument("--pairs", type=int, help="Sign 5..30 AB/BA pairs per case after warmup")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--verify", type=Path)
    parser.add_argument("--verify-key")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    if args.verify is not None:
        if (not args.verify_key or args.pairs is not None or args.files or args.output
                or args.verify.stat().st_size > 2**20):
            parser.error("verify requires a pinned key and a receipt of at most 1 MiB")
        print(json.dumps(verify_report(json.loads(args.verify.read_bytes()), args.verify_key)))
        return
    if args.verify_key or (args.pairs is not None and not 5 <= args.pairs <= 30):
        parser.error("use 5..30 pairs or --verify with --verify-key")
    root = args.repo.resolve(strict=True)
    if not root.is_dir():
        parser.error("--repo must be a directory")
    cases = [args.files] if args.files else [[PREFIX + name + ".py" for name in case] for case in CASES]

    if args.pairs and not args.files:
        cases.extend([
            ["chimera_tp/platform/frontier/ouroboros/" + name + ".py" for name in group]
            for group in (("policy", "fleet", "shadow", "lastpage"),
                          ("colab", "cloud_trial", "colab_job", "streamed"))
        ])
    from chimera_tp import __version__
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime

    with tempfile.TemporaryDirectory(prefix="context-harness-") as tmp:
        runtime = OmegaSpineRuntime(ops_dir=Path(tmp), ephemeral=True, enable_dotnet_build=False)
        try:
            pairs = [
                paired_sample(runtime.mcp, root, files, args.pairs, bool(i % 2))
                if args.pairs else compare(runtime.mcp, root, files, reverse=bool(i % 2))
                for i, files in enumerate(cases)
            ]
        finally:
            runtime.close()
    report = dict(chimera_tp=__version__, stage="lab", pairs=pairs)
    if args.pairs:
        from chimera_tp.platform.frontier.ouroboros.shadow import _sign
        report.update(schema="chimera.context.shadow.v1", stage="shadow", auto_activated=False)
        report = _sign(report)
        verify_report(report, report["verify_key"])
    data = json.dumps(report, indent=2, allow_nan=False)
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="\n") as file:
            file.write(data + "\n")
        print(json.dumps(dict(output=str(args.output), verify_key=report.get("verify_key"))))
    else:
        print(data)


if __name__ == "__main__":
    main()
