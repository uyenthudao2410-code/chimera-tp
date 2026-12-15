"""Local, aggregate-only REM analysis. Reports are Shadow, not execution plans."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from typing import Any


_MIB = 1024**2
_MAX_LINE = 64 * 1024
_ACTION_TYPES = frozenset({
    "atomic_patch", "build", "file_slice", "git_status", "json_query", "list_files", "outline",
    "patch", "pytest", "read", "regex_search", "run_command", "sqlite_ro", "superposition_patch",
    "test", "verify", "xray_batch",
})
_ACTION_ALIASES = {
    "read_file": "read", "chimera_atomic_patch": "atomic_patch", "chimera_commit_verify": "verify",
    "chimera_xray_batch": "xray_batch", "edit_file": "patch",
}
_PLAN_OP = {"file_slice": "read", "read": "read", "regex_search": "grep", "git_status": "git_status",
            "outline": "outline", "json_query": "json_query", "list_files": "list_files"}


def _mapping(obj):
    return obj if isinstance(obj, dict) else {}


def _measure(value, *, high=2**55):
    return value if type(value) in (int, float) and 0 <= value <= high else None


def _count(value):
    return int(_measure(value) or 0)


def audit_cartridge_metabolism(beacon, *, egress_stats=None, rss_budget_mib=80.0):
    beacon, stats = _mapping(beacon), _mapping(egress_stats)
    groups = {key: [] for key in ("verified", "busy_zero_hit", "stale_or_unverified_with_samples",
                                  "dormant_candidates")}
    disabled = busy_verified = 0
    verified_count = 0
    l7 = _mapping(stats.get("l7_cooperative"))
    egress_busy = any(_count(stats.get(key)) for key in ("requests_total", "connect_tunnels")) or _count(l7.get("requests"))
    egress_zero_hit = egress_busy and not (_count(stats.get("cache_hits")) or _count(l7.get("hits")))
    # A CONNECT tunnel is transport traffic. No L7 denominator can be
    # inferred from bytes transferred or from the evidence sample count.
    requests, hits = l7.get("requests"), l7.get("hits")
    valid = type(requests) is int and type(hits) is int and 0 <= hits <= requests
    l7_rate = round(100 * hits / requests, 3) if valid and requests else None
    no_samples = []
    for name, entry in _mapping(beacon.get("cartridges")).items():
        entry = _mapping(entry)
        evidence = _mapping(entry.get("evidence"))
        if entry.get("enabled", evidence.get("enabled", entry.get("status") != "disabled")) is not True:
            disabled += 1
            continue
        samples = evidence.get("sample_count")
        if type(samples) is int and samples == 0:
            no_samples.append(name)
        sampled = _count(samples)
        verified = evidence.get("verification_status") == "verified" and not evidence.get("stale")
        verified_count += int(verified)
        if name == "egress_membrane" and egress_zero_hit:
            group = "busy_zero_hit"
            busy_verified += int(verified)
        elif verified:
            group = "verified"
        elif sampled or evidence.get("stale"):
            group = "stale_or_unverified_with_samples"
        else:
            group = "dormant_candidates"
        groups[group].append(name)
    zero_weight = _mapping(beacon.get("zero_weight"))
    current = _measure(zero_weight.get("daemon_rss_bytes"))
    peak = _measure(zero_weight.get("daemon_peak_rss_bytes"))
    budget = _measure(rss_budget_mib, high=80) or 80.0
    return {**{key: sorted(names) for key, names in groups.items()},
            "counts": {**{key: len(names) for key, names in groups.items()}, "disabled": disabled},
            "verified_evidence_count": verified_count, "verified_busy_zero_hit_count": busy_verified,
            "zero_samples": sorted(no_samples), "zero_sample_count": len(no_samples),
            "l7_hit_rate_pct": l7_rate, "l7_requests": requests if valid else None,
            "rss_mib": round(current / _MIB, 3) if current is not None else _measure(zero_weight.get("daemon_ram_mb")),
            "peak_rss_mib": round(peak / _MIB, 3) if peak is not None else None,
            "rss_budget_mib": budget, "peak_over_budget": peak >= budget * _MIB if peak is not None else None,
            "zero_samples_prove_dormancy": False, "deployment_asserted": False}


def _action_type(row):
    action = _mapping(row.get("action"))
    value = row.get("action_type") or action.get("type") or action.get("tool")
    if isinstance(value, str) and len(value) <= 64:
        value = _ACTION_ALIASES.get(value, value)
        if value in _ACTION_TYPES:
            return value
    return "other"


def _trajectory_records(stream, max_lines, stats):
    remaining = 8 * _MIB
    for _ in range(max_lines):
        line = stream.readline(min(remaining, _MAX_LINE + 1))
        if not line:
            return
        remaining -= len(line)
        if len(line) > _MAX_LINE or (not remaining and not line.endswith(b"\n")):
            stats["overlong_rows"] += 1
            while remaining and not line.endswith(b"\n"):
                line = stream.readline(min(remaining, _MAX_LINE))
                if not line:
                    return
                remaining -= len(line)
        else:
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("record must be an object")
            except (ValueError, RecursionError):
                stats["invalid_rows"] += 1
            else:
                yield row
        if not remaining:
            stats["truncated_files"] += 1
            return
    if stream.read(1):
        stats["truncated_files"] += 1


def audit_trajectories(paths, *, max_files=32, max_lines_per_file=500, max_cu_budget=5.0, repo=None):
    from ..omega_spine.akashic_cortex import _norm_repo

    max_files = min(32, max(0, int(max_files)))
    max_lines = min(500, max(0, int(max_lines_per_file)))
    budget = _measure(max_cu_budget)
    cu_limit = min(5.0, float(budget)) if budget is not None else 0.0
    scoped = _norm_repo(repo) if repo is not None else None
    counts = Counter(dict.fromkeys(("files_read", "unavailable_files", "truncated_files", "invalid_rows",
                                    "overlong_rows", "records", "reported_verified", "out_of_scope_rows"), 0))
    repos, actions, patterns = Counter(), Counter(), Counter()
    files_limited = False
    for i, raw_path in enumerate(paths):
        if i >= max_files:
            files_limited = True
            break
        path = Path(raw_path)
        recent: dict[str, tuple[str, ...]] = {}
        try:
            if not path.is_file():
                counts["unavailable_files"] += 1
                continue
            with path.open("rb") as stream:
                counts["files_read"] += 1
                for row in _trajectory_records(stream, max_lines, counts):
                    explicit = row.get("repo")
                    raw_repo = explicit or row.get("repo_name")
                    key = _norm_repo(raw_repo) if isinstance(raw_repo, str) and len(raw_repo) <= 1024 else ""
                    # A leaf-only label from legacy datasets is not a repository authorization proof.
                    if scoped is not None and (not explicit or key != scoped):
                        counts["out_of_scope_rows"] += 1
                        continue
                    tag = sha256(key.encode("utf-8", errors="surrogatepass")).hexdigest()[:16] if key else "unknown"
                    kind = _action_type(row)
                    repos[tag] += 1
                    actions[kind] += 1
                    counts["records"] += 1
                    counts["reported_verified"] += int(row.get("verified") is True)
                    window = recent.get(tag, ()) + (kind,)
                    if tag != "unknown" and kind != "other":
                        for span in (2, 3):
                            if len(window) >= span and "other" not in window[-span:]:
                                patterns[window[-span:]] += 1
                    recent[tag] = window[-2:]
        except OSError:
            counts["unavailable_files"] += 1
    recurring = [{"action_type_sequence": list(seq), "count": n}
                 for seq, n in sorted(patterns.items(), key=lambda pair: (-pair[1], pair[0])) if n >= 2][:64]
    return {**counts, "files_limited": files_limited, "repo_count": len(repos),
            "repo_counts": dict(sorted(repos.items(), key=lambda item: (-item[1], item[0]))[:64]),
            "action_type_counts": dict(sorted(actions.items())), "recurring_patterns": recurring,
            "training_manifest": {"state": "shadow", "cu_budget_limit": cu_limit, "cu_used": 0.0,
                                  "cloud_dispatched": False, "auto_activated": False}}


def synthesize_egraph_macros(patterns, *, max_proposals=3):
    cap = min(3, max(0, int(max_proposals)))
    proposals = []
    seen = set()
    optimizer = None
    attempted_import = False
    for row in patterns[:64]:
        if len(proposals) >= cap:
            break
        seq = _mapping(row).get("action_type_sequence")
        count = _count(_mapping(row).get("count"))
        if (not isinstance(seq, (list, tuple)) or not 2 <= len(seq) <= 3 or count < 2
                or not all(isinstance(op, str) and op in _PLAN_OP for op in seq)):
            continue
        key = tuple(seq)
        if key in seen:
            continue
        seen.add(key)
        if not attempted_import:
            attempted_import = True
            try:
                from .frontier.egraph_optimizer import ChimeraEGraphOptimizer
            except ImportError:
                pass
            else:
                optimizer = ChimeraEGraphOptimizer()
        result: dict[str, Any] = {"action_type_sequence": list(seq), "count": count, "state": "shadow",
                                  "requires_holdout_gate": True, "auto_activated": False, "executed": False,
                                  "proposal_kind": "evaluate_read_batch", "estimator": "deterministic"}
        if optimizer is not None:
            # Distinct placeholders: repeated operation types do not prove identical arguments.
            ops = [(_PLAN_OP[op], f"arg{i}", f"pattern{i}") if op == "regex_search" else (_PLAN_OP[op], f"arg{i}")
                   for i, op in enumerate(seq)]
            expr = ("seq", *ops) if len(ops) == 2 else ("seq", ops[0], ("seq", *ops[1:]))
            audit = optimizer.optimize_tool_plan(expr)
            result.update(estimator="egraph_symbolic", before_cost=audit["before_cost"], after_cost=audit["after_cost"])
        proposals.append(result)
    return proposals


def run_rem_cycle(*, beacon=None, egress_stats=None, trajectory_paths=(), akashic_db_path=None, repo=None):
    trajectories = audit_trajectories(trajectory_paths, repo=repo)
    detox = {"ok": True, "dry_run": True, "db_exists": False}
    if akashic_db_path is not None and Path(akashic_db_path).is_file():
        from ..omega_spine.akashic_cortex import migrate_canonical_repos_and_detox

        try:
            detox = {"db_exists": True, **migrate_canonical_repos_and_detox(akashic_db_path, dry_run=True, repo=repo)}
        except (sqlite3.Error, OSError, ValueError):
            detox = {"ok": False, "dry_run": True, "db_exists": True, "error": "akashic_audit_unavailable"}
    return {"ok": detox["ok"], "state": "shadow", "auto_activated": False,
            "metabolism": audit_cartridge_metabolism(beacon, egress_stats=egress_stats),
            "trajectories": trajectories, "proposals": synthesize_egraph_macros(trajectories["recurring_patterns"]),
            "akashic": detox}
