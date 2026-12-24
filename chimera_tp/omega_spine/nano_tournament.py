"""Offline, proposal-only function tournament over trusted local JS fixtures.

The Node adapter owns language semantics. This broker pins each input, withholds
the test split from author packets, applies hard gates and never promotes files.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
from typing import Any

from .aa_holdout_gate import evaluate_paired_aa, split_holdout_corpus
from .hotspot_recorder import AutoHotspotRecorder
from .nano_receipt import key_path, sign_report

_MIN_KILL = 0.85
_MIN_MUTANTS = 10
_MAX_CANDIDATES = 8


def _digest(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _model_counter():
    # Optional and out of process from the daemon. Never download a vocabulary
    # on an implicit import. Operators explicitly request model-token scoring.
    import tiktoken

    return tiktoken.get_encoding("o200k_base").encode_ordinary


def mutation_gate(result: dict[str, Any]) -> dict[str, Any]:
    killed = result["killed"]
    if type(killed) is not int or killed < 0:
        raise ValueError("invalid kill count")
    total = killed + sum(len(result[key]) for key in ("survived", "timeouts", "invalid"))
    rate = killed / total if total else 0.0
    return {
        **result, "total": total, "rate": round(rate, 5),
        "threshold": _MIN_KILL,
        "ok": total >= _MIN_MUTANTS and rate >= _MIN_KILL and not result["timeouts"],
    }


def _timing(samples):
    if (len(samples) != 3 or len(samples[0]) < 15 or len(set(map(len, samples))) != 1
            or not all(type(n) in (int, float) and math.isfinite(n) and n > 0
                       for series in samples for n in series)):
        return None
    return evaluate_paired_aa(*samples, min_band=0.01).to_dict()


def timing_passed(timing, mode, cold):
    if not timing:
        return False
    if mode == "performance":
        return (timing["verdict"] == "faster" and timing["speedup"] > 1
                and timing["change"]["q3"] < -timing["aa_band"])
    delta = timing["cand_median_ns"] - timing["orig_median_ns"]
    return mode == "nano" and delta < 50_000 and (timing["verdict"] != "slower" or cold is True)


def stress_gate(data):
    timing = _timing(data.get("samples", []))
    if not timing or timing["orig_median_ns"] <= 0:
        return {"ok": False}
    delta = round(timing["cand_median_ns"] - timing["orig_median_ns"], 2)
    ratio = round(timing["cand_median_ns"] / timing["orig_median_ns"], 6)
    ok = (data["size"] >= 1000 and data["mismatches"] == 0 and delta < 50_000 and ratio <= 2)
    return {"size": data["size"], "scenario": data["scenario"], "mismatches": data["mismatches"],
            "ok": ok, "ratio": ratio, "deltaNs": delta, "rounds": timing["rounds"],
            "origNs": timing["orig_median_ns"], "candidateNs": timing["cand_median_ns"]}


def assess_candidate(data, *, counts, baseline_tokens, tokens, mode="nano", cold=False):
    failures = []
    for suite, expected in counts.items():
        group = data[suite]
        if (expected <= 0 or type(group["count"]) is not int or group["count"] != expected
                or type(group["mismatches"]) is not int or group["mismatches"] != 0):
            failures.append(suite)
    if data.get("effects") is not True:
        failures.append("effects")
    if not 0 < tokens < baseline_tokens:
        failures.append("no_token_reduction")
    timing = _timing(data.get("timings", []))
    if not timing_passed(timing, mode, cold):
        failures.append("aa_" + timing["verdict"] if timing else "timing_unverified")
    stress = stress_gate(data.get("stress", {}))
    if not stress["ok"]:
        failures.append("stress")
    return {
        "eligible": not failures, "reasons": failures, "timing": timing, "stress": stress,
        "tokens": tokens, "saved": baseline_tokens - tokens,
        "sha256": data["sha256"], "effects": data["effects"],
        "lexicalTokens": data["lexicalTokens"], "metrics": data["metrics"],
        **{key: data[key] for key in counts},
    }


def _run(arena, runner, root, recipe, seed, action, candidate="-", hidden=()):
    node = shutil.which("node")
    if not node:
        raise RuntimeError("node not found")
    # Strip credentials, NODE_OPTIONS and external module search overrides.
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL",
    }}
    allowed = [root / "scripts" / "nano-runner.mjs", root / "src" / "nano-islands.js",
               root / "node_modules" / "acorn", root / "package.json", recipe / "contract.json"]
    if action in {"miner", "prepare", "audit", "candidate", "scan"}:
        source = (root / json.loads((recipe / "contract.json").read_text("utf-8"))["source"]).resolve()
        if not source.is_relative_to(root):
            raise ValueError("source outside project")
        allowed.append(source)
    if action in ("tester", "audit", "candidate", "examples", "auditor"):
        allowed.append(recipe / "cases.mjs")
    if action in ("candidate", "auditor"):
        file = (recipe / candidate).resolve(strict=True)
        if file.parent != recipe or file.name != candidate or file.suffix not in {".js", ".mjs"}:
            raise ValueError("candidate must be a local JS declaration")
        allowed.append(file)
    command = [
        node, "--permission", "--max-old-space-size=96",
        *(f"--allow-fs-read={path}" for path in allowed),
        str(runner), action, str(root), str(recipe), str(seed), candidate,
        json.dumps(list(hidden), separators=(",", ":")),
    ]
    run = arena.iron_cage.spawn_caged(
        command, cwd=root, env=env, timeout_s=30.0, use_singleflight=False,
        retain_result=False, work_conserving=True,
    )
    if not run.get("ok") or run.get("timed_out"):
        error = (run.get("stderr") or run.get("stdout") or "no worker output")[:480]
        raise RuntimeError(f"{action} exit={run.get('exit_code')} {error}")
    cage = run.get("caged")
    if not isinstance(cage, dict) or not cage.get("ok") or cage.get("fallback_noop"):
        raise RuntimeError(f"{action} could not attach Iron Cage")
    payload = json.loads(run["stdout"])
    payload["_worker"] = {
        "action": action, "caged": run.get("caged"), "peak_mib": run.get("peak_rss_mib"),
        "elapsed_ms": run.get("elapsed_ms"),
    }
    return payload


def run_nano_tournament(arena, root, recipe, *, seed=48121, model_tokens=False, mode="nano", cold=False):
    if mode not in {"nano", "performance"}:
        raise ValueError("unknown timing mode")
    if key_path().resolve().is_relative_to(Path(root).resolve()):
        raise ValueError("signing key must be outside the project")
    root = Path(root).resolve(strict=True)
    recipe = Path(recipe).resolve(strict=True)
    runner = root / "scripts" / "nano-runner.mjs"
    if not recipe.is_relative_to(root) or not runner.is_file():
        raise ValueError("expected a local project adapter and a recipe inside the project")
    workers = []
    inputs = [runner, root / "src" / "nano-islands.js", recipe / "contract.json", recipe / "cases.mjs"]
    source = (root / json.loads((recipe / "contract.json").read_text("utf-8"))["source"]).resolve()
    if not source.is_relative_to(root):
        raise ValueError("source outside project")
    inputs.append(source)
    frozen = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}

    def seal(result):
        if any(hashlib.sha256(p.read_bytes()).hexdigest() != digest for p, digest in frozen.items()):
            raise RuntimeError("inputs drifted before signing")
        return sign_report(result)

    def stage(action, *args, **kwargs):
        if any(hashlib.sha256(p.read_bytes()).hexdigest() != digest for p, digest in frozen.items()):
            raise RuntimeError("tournament inputs changed")
        payload = _run(arena, runner, root, recipe, seed, action, *args, **kwargs)
        workers.append(payload.pop("_worker"))
        return payload

    prepare = stage("prepare")
    names = prepare["candidates"]
    if not 1 <= len(names) <= _MAX_CANDIDATES or len(set(names)) != len(names):
        raise ValueError("invalid candidate set")
    for name in names:
        file = (recipe / name).resolve(strict=True)
        if file.parent != recipe or file.name != name or file.suffix not in {".js", ".mjs"}:
            raise ValueError("candidate must be a local JS declaration")
        frozen[file] = hashlib.sha256(file.read_bytes()).hexdigest()

    original = prepare.pop("baseline")
    if _digest(original) != prepare["island"]["sha256"]:
        raise ValueError("source hash mismatch")
    encode = _model_counter() if model_tokens else None
    if model_tokens:
        from importlib.metadata import version

        prepare["runtime"]["tiktoken"] = version("tiktoken")
    prepare["runtime"]["python"] = sys.version.split()[0]
    base = len(encode(original)) if encode else prepare["island"]["lexicalTokens"]
    corpus = stage("tester")
    if not 25 <= len(corpus["ids"]) <= 2500 or corpus["edges"] <= 0:
        raise ValueError("need 25-2500 corpus cases and independent edge cases")
    split = split_holdout_corpus(corpus["ids"])
    counts = {"visible": len(split.visible), "hidden": len(split.holdout), "edges": corpus["edges"]}
    expected = {
        "sourceSha256": prepare["sourceSha256"],
        "corpusSha256": _digest(json.dumps(corpus["ids"], separators=(",", ":"))),
        "testsSha256": frozen[recipe / "cases.mjs"],
    }
    audit = stage("audit", hidden=split.holdout_indices)
    if any(audit[k] != v for k, v in expected.items()) or audit["baseline"] != {
        "count": sum(counts.values()), "mismatches": 0,
    }:
        raise ValueError("unverified baseline or corpus drift")

    mutation = mutation_gate(audit["mutation"])
    results = []
    report = {
        **prepare, **expected, "schema": 2, "mode": mode, "coldPath": cold,
        "seed": seed, "counts": counts, "contractSha256": frozen[recipe / "contract.json"],
        "runnerSha256": frozen[runner], "sourceFile": source.relative_to(root).as_posix(),
        "unit": "o200k_base" if encode else "acorn", "baselineTokens": base,
        "holdoutSha256": split.holdout_sha256, "mutation": mutation, "workers": workers,
        "candidates": results, "winner": None, "auto_activated": False,
        "status": "test_suite_rejected" if not mutation["ok"] else "keep_original",
    }
    if not mutation["ok"]:
        return seal(report)
    profile = AutoHotspotRecorder()
    for name in names:
        try:
            data = stage("candidate", name, split.holdout_indices)
            if any(data[k] != v for k, v in expected.items()) or _digest(data["code"]) != data["sha256"]:
                raise ValueError("evidence mismatch")
            tokens = len(encode(data["code"])) if encode else data["lexicalTokens"]
            item = assess_candidate(data, counts=counts, baseline_tokens=base, tokens=tokens,
                                    mode=mode, cold=cold)
            if item["timing"]:
                for ns in data["timings"][0]:
                    profile.record(prepare["island"]["name"], round(ns))
            results.append({"name": name, **item})
        except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
            results.append({"name": name, "eligible": False, "reasons": [str(exc)[:300]]})
    passed = [r for r in results if r["eligible"]]
    if passed:
        best = min(passed, key=lambda r: (
            r["tokens"], len(r["metrics"]["abstractions"]),
            len(r["metrics"]["helpersWithSingleCaller"]), -r["timing"]["speedup"], r["name"],
        ))
        report.update(winner=best["name"], status="proposed", savedPerRead=best["saved"])
    if not any(r.get("timing") for r in results):
        report["status"] = "verification_failed"
    report["benchmarkProfile"] = profile.report()
    return seal(report)


@contextmanager
def role_session(arena, root, recipe, role, *, candidate="-", session_id=None):
    """Supply a packet in memory while scoped hook/MCP reads are disabled.

    The broker must retain this context until the last tool response and bind
    the returned ID to any calls it forwards to other threads in this process.
    """
    from .nano_guard import restricted_session

    if role not in ("miner", "tester", "author", "auditor"):
        raise ValueError("unknown nano role")
    root = Path(root).resolve(strict=True)
    recipe = Path(recipe).resolve(strict=True)
    if not recipe.is_relative_to(root):
        raise ValueError("recipe outside project")
    action = "examples" if role == "tester" else role
    packet = _run(arena, root / "scripts" / "nano-runner.mjs", root, recipe, 0, action, candidate)
    packet.pop("_worker")
    cid = session_id or "nano-" + os.urandom(16).hex()
    with restricted_session(cid, role):
        yield cid, packet


def main():
    from .precog_tournament import ShadowTournament

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("recipe", type=Path)
    cli.add_argument("--seed", type=int, default=48121)
    cli.add_argument("--model-tokens", action="store_true")
    cli.add_argument("--mode", choices=("nano", "performance"), default="nano")
    cli.add_argument("--cold-path", action="store_true", help="allow sub-50us overhead off the hot path")
    cli.add_argument("--init-key", action="store_true", help="enroll a new local signing key once")
    cli.add_argument("--output", type=Path)
    cli.add_argument("--role", choices=("miner", "tester", "author", "auditor", "scan"))
    cli.add_argument("--candidate", default="-", help="auditor view only")
    args = cli.parse_args()
    if args.init_key:
        from .nano_receipt import initialize_key

        initialize_key()
    arena = ShadowTournament()
    if args.role:
        root = args.root.resolve(strict=True)
        recipe = args.recipe.resolve(strict=True)
        if not recipe.is_relative_to(root):
            cli.error("recipe must reside inside root")
        if args.role == "scan":
            report = _run(arena, root / "scripts" / "nano-runner.mjs", root, recipe, args.seed, "scan")
            report.pop("_worker")
        else:
            with role_session(arena, root, recipe, args.role, candidate=args.candidate) as (_, packet):
                report = packet
    else:
        report = arena.run_nano(
            args.root, args.recipe, seed=args.seed, model_tokens=args.model_tokens,
            mode=args.mode, cold=args.cold_path,
        )
    payload = json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False)
    if args.output:
        with args.output.open("x", encoding="utf-8") as out:
            out.write(payload + "\n")
    else:
        print(payload)
    return int(report.get("status") in {"test_suite_rejected", "verification_failed"})


if __name__ == "__main__":
    sys.exit(main())
