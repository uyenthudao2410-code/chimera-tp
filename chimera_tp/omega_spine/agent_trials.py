"""Shadow-only comparisons of small, deterministic changes.

The ordinary oracle and a distinct holdout command each emit a JSON object
with a Boolean 'pass' and a deterministic 'value'. Clock measurements come
from the cage, never from candidate-provided scores. No winner is installed.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from ..platform.verification_inputs import capture
from .aa_holdout_gate import Verdict, evaluate_paired_aa, verify_differential_replay


def _metric(row: dict, holdout=False):
    block = (row.get("holdout_report") or {}) if holdout else row
    obj = block.get("raw_metric")
    if not isinstance(obj, dict) or obj.get("pass") is not True or "value" not in obj:
        raise ValueError("oracle_value_missing")
    data = json.dumps(obj["value"], sort_keys=True, allow_nan=False).encode()
    if len(data) > 65536:
        raise ValueError("oracle_value_too_large")
    return hashlib.sha256(data).hexdigest()


def _variant(item, allowed):
    # Trials change only operator-designated implementation files. No
    # per-candidate oracle overrides or arbitrary file creation/deletion.
    name = str(item.get("name") or "")
    if not name or name in ("control", "repeat") or len(name) > 64:
        raise ValueError("invalid_name")
    patches = item.get("edits")
    if not isinstance(patches, list) or not 1 <= len(patches) <= 8:
        raise ValueError("expected_1_to_8_edits")
    edits = []
    for patch in patches:
        path = str(patch.get("path") or "").replace("\\", "/")
        old, new = patch.get("old"), patch.get("new")
        if (path not in allowed or not isinstance(old, str) or not isinstance(new, str)
                or not old or old == new or len(old) + len(new) > 65536):
            raise ValueError("invalid_trial_edit")
        edits.append(dict(path=path, old=old, new=new))
    return {"name": name, "edits": edits}


def _run(tournament, root, specs, oracle, holdout, timeout):
    result = tournament.run(root, specs, oracle_cmd=oracle, timeout_s=timeout,
                            isolation="copy", record_history=False,
                            holdout_spec={"holdout_cmd": holdout} if holdout else None)
    if not result.get("ok"):
        raise ValueError(result.get("error", "trial_failed"))
    return {row["name"]: row for row in result["rankings"]}


def _trial_contract(raw, changed):
    """An optional, bounded proposal. It can only tighten the existing gates."""
    if raw is None:
        return None
    if not isinstance(raw, str) or len(raw.encode("utf8")) > 1024:
        raise ValueError("invalid_trial_contract")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError("invalid_trial_contract") from None
    if (not isinstance(data, dict) or set(data) != {"max_files", "rss_mib", "min_gain_pct"}
            or any(type(value) is not int for value in data.values())
            or not 1 <= data["max_files"] <= 24 or not 1 <= data["rss_mib"] <= 80
            or not 5 <= data["min_gain_pct"] < 100):
        raise ValueError("invalid_trial_contract")
    if len(changed) > data["max_files"]:
        raise ValueError("trial_file_budget")
    return data


def _check_memory(contract, rows=None):
    if contract is None or rows is None:
        return
    if not rows:
        raise ValueError("trial_peak_rss_unavailable_or_over_budget")
    for row in rows:
        peak = row.get("peak_rss_mib") if isinstance(row, dict) else None
        if not (isinstance(peak, (int, float)) and type(peak) is not bool
                and math.isfinite(float(peak)) and 0.0 < float(peak) < float(contract["rss_mib"])):
            raise ValueError("trial_peak_rss_unavailable_or_over_budget")


def trial(tournament, root: Path, changed: list[str], args: dict) -> dict:
    from .python_impact import _is_test

    oracle, holdout = args.get("oracle_cmd"), args.get("holdout_cmd")
    if not oracle or not holdout or oracle == holdout:
        return {"ok": False, "error": "distinct_oracle_and_holdout_required"}
    allowed = {p for p in changed if (root / p).is_file() and not _is_test(p)
               and "tests" not in Path(p).parts and Path(p).name != "conftest.py"}
    settings = args.get("candidates") or []
    mutants = args.get("mutations") or []
    if not 1 <= len(settings) <= 3 or not 1 <= len(mutants) <= 3:
        return {"ok": False, "error": "expected_1_to_3_candidates_and_mutations"}
    rounds = min(9, max(1, int(args.get("rounds") or 1)))
    timeout = min(30.0, max(1.0, float(args.get("timeout_s") or 8)))
    try:
        contract = _trial_contract(args.get("content"), changed)
    except ValueError as exc:
        return dict(ok=False, error=str(exc), promoted=False)
    before = capture(root, ["trial", changed, oracle, holdout])
    if not before.reusable:
        return {"ok": False, "error": before.reason}
    try:
        variants = [_variant(item, allowed) for item in settings]
        mutations = [_variant(item, allowed) for item in mutants]
        names = [v["name"] for v in variants + mutations]
        if len(names) != len(set(names)):
            raise ValueError("duplicate_name")
        controls = [{"name": "control"}, {"name": "repeat"}]
        initial = _run(tournament, root, controls, oracle, holdout, timeout)
        if not all(initial[key]["pass"] for key in ("control", "repeat")):
            raise ValueError("baseline_failed")
        _check_memory(contract, initial.values())
        reference = [_metric(initial["control"], flag) for flag in (False, True)]
        if reference != [_metric(initial["repeat"], flag) for flag in (False, True)]:
            raise ValueError("unstable_baseline")

        mutation_rows = _run(tournament, root, mutations, oracle, None, timeout)
        killed = []
        for name, row in mutation_rows.items():
            # A crash, launch failure, syntax error or timeout isn't a kill.
            metric = row.get("raw_metric")
            if (row.get("exit_code") in (0, 1) and not row.get("timed_out")
                    and isinstance(metric, dict) and metric.get("pass") is False
                    and metric.get("assertion") is True):
                killed.append(name)
        mutation_evidence = dict(killed=sorted(killed), total=len(mutations),
                                 undetected=sorted(set(mutation_rows) - set(killed)))
        if len(killed) != len(mutations):
            return dict(ok=False, error="mutation_gate_failed", mutation=mutation_evidence,
                        promoted=False)

        _check_memory(contract, mutation_rows.values())
        comparisons = {v["name"]: {"times": [], "reason": "", "misses": 0} for v in variants}
        originals, repeats = [], []
        for index in range(rounds):
            pending = [v for v in variants if not comparisons[v["name"]]["reason"]]
            if not pending:
                break
            if index == 0:
                rows = {**initial, **_run(tournament, root, pending, oracle, holdout, timeout)}
            else:
                specs = controls + pending
                offset = index % len(specs)
                rows = _run(tournament, root, specs[offset:] + specs[:offset], oracle, holdout, timeout)
            for key, series in (("control", originals), ("repeat", repeats)):
                row = rows[key]
                if not row["pass"] or [_metric(row, f) for f in (False, True)] != reference:
                    raise ValueError("baseline_drift")
                series.append(row["elapsed_ms"] * 1e6)
            for v in pending:
                row = rows[v["name"]]
                record = comparisons[v["name"]]
                if not row["pass"] or not row.get("holdout_verified"):
                    record["reason"] = "oracle_or_holdout_failed"
                    continue
                try:
                    actual = [_metric(row, flag) for flag in (False, True)]
                except ValueError:
                    record["reason"] = "missing_or_invalid_value"
                    continue
                replay = verify_differential_replay(
                    reference.__getitem__, actual.__getitem__, [(0,), (1,)], every_n=2,
                )
                if not replay.ok:
                    record["reason"] = "output_mismatch"
                    continue
                record["times"].append(row["elapsed_ms"] * 1e6)
                if contract:
                    control = (originals[-1] + repeats[-1]) / 2
                    gain = 100 * (1 - record["times"][-1] / control) if control > 0 else 0
                    record["misses"] = record["misses"] + 1 if gain < contract["min_gain_pct"] else 0
                    if record["misses"] >= 3:
                        record["reason"] = "three_rounds_below_gain_floor"
            _check_memory(contract, rows.values())
        if capture(root, ["trial", changed, oracle, holdout]) != before:
            raise ValueError("inputs_changed")

        results = []
        for name, record in comparisons.items():
            cleared = not record["reason"] and len(record["times"]) == rounds
            floor = contract["min_gain_pct"] / 100 if contract else 0.03
            noise = evaluate_paired_aa(originals, repeats, record["times"], min_band=floor)
            review = (cleared and rounds >= 5 and noise.verdict == Verdict.FASTER
                      and min(originals + repeats + record["times"]) > 0)
            results.append(dict(
                name=name, equivalent=cleared, reason=record["reason"], review=review,
                measured_rounds=len(record["times"]),
                timing=noise.to_dict() if cleared else None,
                decision=("review" if review else "reject" if not cleared else "insufficient_gain"),
            ))
        return dict(ok=True, stage="shadow", promoted=False, rounds=len(originals),
                    requested_rounds=rounds, contract=contract,
                    baseline_sha256=before.sha256, reference=reference,
                    mutation=mutation_evidence, results=results,
                    review=[r["name"] for r in results if r["review"]])
    except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
        return dict(ok=False, error=str(exc)[:120], promoted=False)
