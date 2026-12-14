"""Goal-oriented MCP workflows. Keep only bounded metadata between turns."""
from __future__ import annotations

import hashlib
import re
import sys
import time
import uuid
from collections import Counter
from pathlib import Path

from ..platform.verification_inputs import environment_id


def _memory():
    from ..platform.process_memory import memory_sample
    return memory_sample()


def observe(server, name, fn, args):
    """Attribute sampled RSS and process high-water changes, never raw prompts."""
    start = time.perf_counter_ns()
    before = _memory()
    out = None
    try:
        out = fn(args)
        return out
    finally:
        after = _memory()
        dt = time.perf_counter_ns() - start
        result = out if isinstance(out, dict) else {}
        verification = result.get("verify") or result.get("verification") or result
        if not isinstance(verification, dict):
            verification = result
        row = dict(tool=name, ms=round(dt / 1e6, 3), ok=bool(result.get("ok")),
                   cache_hit=bool(verification.get("cache_hit")), rss_before=before[0],
                   rss_after=after[0], peak_before=before[1], peak_after=after[1],
                   private_after=after[2], worker_peak=result.get("worker_peak_mib"))
        with server._lock:
            server._operation_samples.append(row)


def review(server):
    from .hotspot_recorder import get_hotspot_recorder

    with server._lock:
        samples = list(server._operation_samples)
    proposals = []
    for name, count in Counter(s["tool"] for s in samples).most_common():
        cohort = [s for s in samples if s["tool"] == name]
        peak_growth = max(s["peak_after"] - s["peak_before"] for s in cohort)
        times = sorted(s["ms"] for s in cohort)
        median_ms = (times[(count - 1) // 2] + times[count // 2]) / 2
        record = dict(tool=name, count=count, median_ms=round(median_ms, 4),
                      p95_ms=times[(95 * count - 1) // 100], failures=sum(not s["ok"] for s in cohort),
                      hits=sum(s["cache_hit"] for s in cohort),
                      peak_growth_mib=round(peak_growth, 2))
        if peak_growth > 5:
            record["next"] = "profile_in_isolation"
        elif record["failures"]:
            record["next"] = "reproduce_failures"
        elif count >= 5 and record["p95_ms"] > max(50, 3 * record["median_ms"]):
            record["next"] = "replay_slow_tail"
        else:
            record["next"] = "collect_samples"
        proposals.append(record)
    hotspots = get_hotspot_recorder().report()["hotspots"]
    return dict(ok=True, stage="review", promoted=False, proposals=proposals,
                recent=samples[-5:], samples=len(samples),
                hotspots=[h for h in hotspots if h["optimize_candidate"]][:5],
                units="process MiB, wall ms; concurrent calls may overlap")


def _previous(server, repo, cid, token):
    if not token:
        return {}
    with server._lock:
        previous = server._cycle_contexts.get(token, {})
    if (previous.get("repo") == repo and previous.get("cid") == cid
            and time.monotonic() - previous["at"] <= 1800):
        return previous
    return {}


def _remember(server, state):
    token = uuid.uuid4().hex
    with server._lock:
        server._cycle_contexts[token] = state
        while len(server._cycle_contexts) > 32:
            server._cycle_contexts.popitem(last=False)
    return token


_TEST_RUNNERS = frozenset(("pytest", "unittest", "dotnet_test", "node_test", "polyglot"))


def _failure(verification, selected):
    if not verification or verification.get("ok"):
        return None
    output = "\n".join(str(verification.get(k) or "") for k in ("stdout", "stderr"))
    failed = [test for test in selected
              if re.search(r"(?:FAILED|ERROR)\s+" + re.escape(test) + r"(?:::|\s|$)",
                           output.replace("\\", "/"))]
    failed.extend(test for suite in verification.get("suites", ()) if not suite["ok"]
                  for test in suite["tests"] if test not in failed)
    if not failed and verification.get("runner") in _TEST_RUNNERS:
        # Truncated diagnostics and unittest output may omit a file path.
        # Keep the whole failed batch until an equivalent retry succeeds.
        failed = list(selected)
    return dict(signature=hashlib.sha256(output.encode("utf-8", "replace")).hexdigest()[:16],
                tests=failed, exit_code=verification.get("exit_code"),
                stage=verification.get("stage", verification.get("runner", "execution")))


def context_batch(repo: Path, reads: list[dict], hashes: dict) -> dict:
    """Read small heads against the graph snapshot without caching entire lines."""
    from .streamable_mcp import _confine_path

    results = []
    if len(reads) > 4:
        return dict(ok=False, results=[], error="context_limit")
    for spec in reads:
        path = spec["path"]
        try:
            target, rel = _confine_path(repo, path)
            if rel != path or not target.is_file():
                raise ValueError("missing context file")
            digest = hashlib.sha256()
            with target.open("rb") as stream:
                # Four UTF-8 bytes per character, plus room for CRLF folding.
                head = stream.read(2048)
                digest.update(head)
                total = len(head)
                while chunk := stream.read(65536):
                    total += len(chunk)
                    if total > 4 * 1024 * 1024:
                        raise ValueError("source grew beyond graph limit")
                    digest.update(chunk)
            if digest.hexdigest() != hashes.get(path):
                raise ValueError("graph changed during context read")
            lines = head.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
            content = "\n".join(lines.split("\n", 12)[:12]).rstrip("\n")[:420]
            results.append(dict(ok=True, path=path, content=content))
        except (OSError, ValueError):
            return dict(ok=False, results=[], error="inputs_changed")
    return dict(ok=True, results=results)


def run_cycle(server, repo: Path, args: dict):
    from .streamable_mcp import _confine_path

    goal = str(args.get("goal") or "inspect")
    if goal == "review":
        return review(server)
    if goal not in ("inspect", "verify", "trial"):
        return {"ok": False, "error": "invalid_goal"}
    if goal in ("verify", "trial") and sys.platform.startswith("linux"):
        from ..platform.peer_guard import guarded_build_required, in_verified_slot
        if not in_verified_slot():
            return guarded_build_required()
    raw = args.get("changed_files") or args.get("files")
    if not isinstance(raw, list) or not 1 <= len(raw) <= 24:
        return {"ok": False, "error": "expected_1_to_24_changed_files"}
    try:
        changed = list(dict.fromkeys(_confine_path(repo, str(f))[1] for f in raw))
        if any(len(f) > 512 or f == "." for f in changed):
            raise ValueError("invalid_path")
    except (OSError, ValueError):
        return {"ok": False, "error": "invalid_changed_file"}
    if goal == "trial":
        from .agent_trials import trial
        return trial(server.tournament, repo, changed, args)
    if all(f.endswith(".py") for f in changed):
        from .python_impact import impact
    else:
        from .polyglot_impact import impact, language
        if not all(language(f) for f in changed):
            return {"ok": False, "error": "unsupported_input"}
    cid = str(args.get("conversation_id") or "agent-cycle")[:128]
    prior = _previous(server, repo, cid, str(args.get("previous") or ""))
    try:
        limit = int(args.get("test_limit") or 12)
        timeout = float(args.get("timeout_s") or 60)
        if not 0 < timeout <= 3600:
            raise ValueError("timeout")
    except (TypeError, ValueError, OverflowError):
        return {"ok": False, "error": "invalid_test_limit_or_timeout"}
    previous_failure = prior.get("failure") if prior.get("changed") == changed else None
    plan = impact(repo, changed, limit=limit,
                  previous_failures=(previous_failure or {}).get("tests", []))
    hashes = plan.pop("context")
    current_env = environment_id()
    invalidated = [p for p, h in prior.get("hashes", {}).items() if hashes.get(p) != h]
    env_changed = bool(prior and prior["env"] != current_env)
    seen = {p for p in prior.get("seen", ()) if p in hashes and p not in invalidated}
    ordered = list(dict.fromkeys(changed + plan["tests"] + list(hashes)))
    todo = [p for p in ordered if hashes.get(p) and p not in seen][:4]
    reads = [dict(op="file_slice", path=p, start_line=1, end_line=12) for p in todo]
    outstanding = set((previous_failure or {}).get("tests", ())).difference(plan["tests"])
    complete = plan.get("complete", True)
    verify = goal == "verify" and bool(plan["tests"]) and not outstanding and complete
    transaction = server._execute_turn_transaction({
        "repo": str(repo), "conversation_id": cid, "reads": reads, "bypass_cache": True,
        "stop_on_read_error": True, "max_result_bytes": 6400,
        "verify": dict(changed_files=changed, _selected_tests=plan["tests"],
                       _source_digest=plan.get("source_digest"), test_limit=limit,
                       force=bool(args.get("force")), offload="local", auto_harvest=False,
                       timeout_s=timeout) if verify else False,
    }, context_hashes=hashes)
    snippets = []
    read_items = (transaction.get("reads") or {}).get("results", [])
    for path, item in zip(todo, read_items):
        if item.get("ok") and item.get("content") is not None:
            snippets.append(dict(path=path, head=str(item["content"])[:420]))
            seen.add(path)
    verification = transaction.get("verify") or {}
    failure = _failure(verification, plan["tests"])
    receipt = verification.get("receipt") or {}
    read_error = (transaction.get("reads") or {}).get("error")
    stable = not read_error and receipt.get("reason") != "inputs_changed"
    passed = bool(verification.get("ok") and stable and verification.get("runner") in _TEST_RUNNERS)
    proof = None
    if verification:
        proof = {key: verification[key] for key in
                 ("runner", "exit_code", "receipt", "cache_hit", "elapsed_ms", "stage", "error",
                  "suites", "retryable", "build_mode", "build")
                 if key in verification}
        proof["ok"] = passed
        if not passed:
            proof["diagnostic"] = (str(verification.get("stdout") or "") + "\n"
                                   + str(verification.get("stderr") or ""))[-900:]
    evidence = dict(previous_failure=previous_failure, failure=failure,
                    hypothesis=str(args.get("hypothesis") or "")[:240],
                    invalidated=invalidated[:16], environment_changed=env_changed,
                    verified_after_change=bool(previous_failure and passed and (invalidated or env_changed)))
    if previous_failure and prior.get("hypothesis"):
        evidence["prior_hypothesis"] = prior["hypothesis"]
    remembered_failure = failure if verification else previous_failure
    token = _remember(server, dict(repo=repo, cid=cid, changed=changed, hashes=hashes, env=current_env,
                                   seen=seen if stable else set(), at=time.monotonic(),
                                   failure=remembered_failure, hypothesis=evidence["hypothesis"]))
    response = dict(ok=bool(transaction["ok"] and (goal != "verify" or passed)),
                    goal=goal, context_id=token, resumed=bool(prior), plan=plan, context=snippets,
                    evidence=evidence, verify=proof, phases=["impact", *transaction["phases_executed"]],
                    files_read=len(reads), unchanged_skipped=len(seen) - len(snippets))
    if goal == "verify" and outstanding:
        response["error"] = "prior_tests_not_verified"
        evidence["outstanding_tests"] = sorted(outstanding)
    elif goal == "verify" and not plan["tests"]:
        response["error"] = "no_tests_selected"
    elif goal == "verify" and not complete:
        response["error"] = "incomplete_selection"
    elif not stable:
        response["error"] = read_error or "inputs_changed"
        response["retryable"] = True
    elif verify and not verification:
        response["error"] = "verification_not_run"
    return response
