"""Opt-in, bounded experiments on agent_cycle's context selection rule.

Probe file sets on one immutable impact plan. Only the selected set is read.
A complete path means that each file's head was supplied in this context,
not that the agent saw a particular line or that a repair is correct.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

_STRATEGIES = ("pairs", "paths")
_PARTIAL_SCAN = {"graph_limit", "test_limit", "unparsed_imports", "scan_limit",
                 "large_source", "directory_limit"}


def _paths(plan, changed, hashes):
    # The graph can return a truncated prefix, filename matches and fallbacks.
    # None of those is evidence for a complete dependency path.
    paths = []
    for row in plan["evidence"]:
        path = tuple(row["path"])
        if (row["reason"] in ("imports", "project_reference")
                and len(path) >= 2 and len(path) == row["hops"] + 1
                and len(set(path)) == len(path) and path[0] in changed
                and path[-1] == row["test"] and row["test"] in plan["tests"]
                and all(hashes.get(name) for name in path)):
            paths.append(path)
    return list(dict.fromkeys(paths))


def _covered(paths, visible):
    return {path for path in paths if visible.issuperset(path)}


def _propose(strategy, paths, seen, pinned, baseline, failed):
    """Pack endpoints or entire paths. Break ties in impact-plan order."""
    picked = list(pinned)
    visible = seen.union(picked)
    remaining = [(path[0], path[-1]) if strategy == "pairs" else path for path in paths]

    def priority(group):
        return group[-1] not in failed, sum(name not in visible for name in group)

    while remaining and len(picked) < len(baseline):
        group = min(remaining, key=priority)
        remaining.remove(group)
        missing = [name for name in group if name not in visible]
        if len(picked) + len(missing) <= len(baseline):
            picked.extend(missing)
            visible.update(missing)
    picked.extend(name for name in baseline if name not in visible)
    return picked[:len(baseline)]


def _pack(paths, seen, pinned, baseline, failed, greedy):
    """Compare unions of missing files, including paths with a shared bridge.

    One head is always pinned, leaving at most three slots. A useful addition
    must complete at least one path, so we need not enumerate all file subsets.
    Keep the greedy answer if the search hits its cap without a strict gain.
    """
    room = len(baseline) - len(pinned)
    if room < 1 or len(paths) > 24:
        return greedy, 0
    visible = seen.union(pinned)
    groups = list(dict.fromkeys(frozenset(path).difference(visible) for path in paths))
    groups = [group for group in groups if 0 < len(group) <= room]
    if not groups:
        return greedy, 0
    incumbent = _covered(paths, seen.union(greedy))
    required = {path for path in incumbent if path[-1] in failed}
    winner = None
    # Preserve insertion order so the same snapshot yields the same decision.
    states = {frozenset(): None}
    for group in groups:
        for state in tuple(states):
            extra = state | group
            if len(extra) > room or extra in states:
                continue
            states[extra] = None
            covered = _covered(paths, visible.union(extra))
            if len(covered) > len(incumbent) and required.issubset(covered):
                winner, incumbent = extra, covered
                required = {path for path in covered if path[-1] in failed}
            if len(states) >= 256:
                break
        if len(states) >= 256 or len(incumbent) == len(paths):
            break
    if winner is None:
        return greedy, len(states) - 1
    chosen = list(dict.fromkeys(name for path in paths for name in path if name in winner))
    return [*pinned, *chosen], len(states) - 1


def _routing_mode():
    """Only the local ENDO reader can reduce the explicit probe budget."""
    from ..platform.frontier.ouroboros.policy import read_policy

    try:
        sample = read_policy()
    except (OSError, ValueError, OverflowError):
        return "unavailable"
    return sample["plan"]["mode"] if sample["ok"] else "unavailable"


def _compose(baseline, pinned, proposal, covered):
    """Keep edits that complete a path. Return spare slots to the original request."""
    needed = set(pinned)
    for path in covered:
        needed.update(path)
    result = [name for name in proposal if name in needed]
    result.extend(name for name in baseline if name not in needed)
    return result[:len(baseline)]


@dataclass(frozen=True)
class Selection:
    files: list[str]
    report: dict
    shape: tuple = ()

    def observe(self, snippets, *, stable, proof_sha256=None):
        """Return an auditable decision and, at most, a small non-executable hint."""
        report = dict(self.report, learned=False)
        delivered = stable and [item["path"] for item in snippets] == self.files
        report["delivered"] = delivered
        if not delivered or report["selected"] == "baseline":
            return report, None
        if (report["partial"] or report.get("routing") == "pressure"
                or not isinstance(proof_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", proof_sha256)):
            return report, None
        report["learned"] = True
        lesson = dict(shape=self.shape, strategy=report["selected"],
                      input_sha256=report["input_sha256"], baseline=report["baseline"],
                      covered=report["composed"], proof_sha256=proof_sha256)
        return report, lesson


def select(plan, changed, hashes, seen, baseline, *, budget, lessons=(), lost_scope=False,
           inspect=False):
    """Propose, probe and compose without a second graph scan or test execution."""
    warnings = set(plan["warnings"])
    partial = bool(warnings) or not plan.get("complete", True) or lost_scope
    report = dict(stage="lab", promoted=False, metric="complete_paths", selected="baseline",
                  baseline=None, probes={}, composed=None, suggested_by=None, partial=partial)
    # A capped scan can guide read-only inspection of observed paths. It cannot
    # teach a lesson, borrow experience or alter a verification with warnings.
    if partial and (lost_scope or not inspect or not warnings or warnings - _PARTIAL_SCAN):
        return Selection(baseline, dict(report, reason="uncertain_scope"))
    if partial:
        lessons = ()
    paths = _paths(plan, changed, hashes)
    if not paths:
        return Selection(baseline, dict(report, reason="no_complete_paths"))

    initial = _covered(paths, seen.union(baseline))
    report["baseline"] = report["composed"] = len(initial)
    if len(initial) == len(paths) or not baseline:
        return Selection(baseline, dict(report, reason="no_gap"))

    failed = {row["test"] for row in plan["evidence"] if row["previously_failed"]}
    indirect = any(len(path) > 2 for path in paths)
    shape = (plan["scope"], indirect, bool(failed))
    snapshot = (shape, changed, hashes, sorted(seen), baseline, paths, sorted(failed))
    digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode())
    report["input_sha256"] = digest.hexdigest()
    mode = report["routing"] = _routing_mode()
    strategies = list(_STRATEGIES)
    if mode == "pressure":
        # Keep the complete-chain heuristic, skip extra search and experience.
        strategies = ["paths" if indirect else "pairs"]
        lessons = ()
    for lesson in lessons:
        if (lesson["shape"] == shape and lesson["input_sha256"] != report["input_sha256"]
                and lesson["strategy"] in strategies and lesson["covered"] > lesson["baseline"]):
            # Experience changes probe order only. Every proposal faces the new baseline.
            strategies.remove(lesson["strategy"])
            strategies.insert(0, lesson["strategy"])
            report["suggested_by"] = lesson["input_sha256"]
            break

    protected = {baseline[0], *failed}
    for path in initial:
        protected.update(path)
    protected.update(set(changed).intersection(plan["tests"]))
    pinned = [name for name in baseline if name in protected]
    best, best_paths = baseline, initial
    # Both strategies produce the same plan for direct dependencies.
    if not indirect:
        budget = 1
    report["search_states"] = 0
    for strategy in strategies[:budget]:
        proposal = _propose(strategy, paths, seen, pinned, baseline, failed)
        if mode != "pressure" and (strategy == "paths" or not indirect):
            proposal, report["search_states"] = _pack(
                paths, seen, pinned, baseline, failed, proposal
            )
        covered = _covered(paths, seen.union(proposal))
        report["probes"][strategy] = len(covered)
        # A tie keeps the incumbent. Never trade a previously complete path
        # for unrelated ones.
        if initial.issubset(covered) and len(covered) > len(best_paths):
            best, best_paths = proposal, covered
            report["selected"] = strategy
    if best_paths == initial:
        return Selection(baseline, dict(report, reason="no_gain"))
    composed = _compose(baseline, pinned, best, best_paths)
    final = _covered(paths, seen.union(composed))
    if not best_paths.issubset(final):
        return Selection(baseline, dict(report, selected="baseline", reason="composition_regressed"))
    report.update(reason="more_complete_paths", composed=len(final))
    return Selection(composed, report, shape)
