"""Run eight single-fault mutants in fresh interpreters without editing the checkout."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MATH = "tests/test_transcendence_math.py::"
SYSTEMS = "tests/test_transcendence_systems.py::"
MUTANTS = (
    ("sheaf_cohomology", "consistent=obstruction is None", "consistent=True",
     MATH+"test_sheaf_cycle_faces_and_witness"),
    ("wasserstein_fluid", "abs(fsum(row)-a)", "0.0", MATH+"test_transport_hall_cut_deadline_boundary_forbidden_edges_and_zero_mass"),
    ("noether_invariant", "max(train_peak, holdout_peak)", "train_peak",
     MATH+"test_learned_products_holdout_and_in_range_violations"),
    ("padic_cortex", "//self.width if diff", "//(self.width+1) if diff",
     MATH+"test_ast_parent_map_and_calibrated_drift"),
    ("propagator_mind", "cost+self.penalties[item]", "cost+1",
     SYSTEMS+"test_tms_repairs_match_exhaustive_weighted_oracle"),
    ("maxwell_demon", "hashlib.sha256(raw).hexdigest() != digest", "False",
     SYSTEMS+"test_reuse_cross_process_and_verified_import"),
    ("godel_engine", 'effect["paired_ci95_ns"][1] < -policy["minimum_gain_ns"]', "True",
     SYSTEMS+"test_proof_gate_all_outcomes_and_review_diff"),
    ("functor_os", "if left != right:", "if False:", SYSTEMS+"test_finite_adjunction_naturality_and_adapter_fallback"),
)


def check_baseline(mutants=MUTANTS, *, runner=subprocess.run):
    """Verify every unique target test passes unmutated before running any mutant."""
    unique_tests = list(dict.fromkeys(test for _, _, _, test in mutants))
    if not unique_tests:
        return {}
    cmd = [sys.executable, "-m", "pytest", "-v", "--tb=line", *unique_tests]
    run = runner(cmd, cwd=ROOT, capture_output=True, text=True, errors="replace", timeout=120)
    if run.returncode == 0 and all((test + " PASSED") in run.stdout for test in unique_tests):
        return {}
    failures = {}
    for test in unique_tests:
        single = runner(
            [sys.executable, "-m", "pytest", "-v", "--tb=line", test],
            cwd=ROOT,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=40,
        )
        if single.returncode != 0 or (test + " PASSED") not in single.stdout:
            failures[test] = (single.stdout + single.stderr).strip()[-800:]
    if not failures:
        failures["__combined__"] = (run.stdout + run.stderr).strip()[-800:]
    return failures


def run_mutations(mutants=MUTANTS, *, runner=subprocess.run):
    baseline_failures = check_baseline(mutants, runner=runner)
    baseline_ok = not baseline_failures
    results = {}
    for i, (name, _, _, test) in enumerate(mutants):
        if test in baseline_failures or "__combined__" in baseline_failures:
            results[name] = False
            detail = baseline_failures.get(test) or baseline_failures.get("__combined__", "")
            if detail:
                print(f"[baseline-failed] {name} ({test}):\n{detail}", file=sys.stderr)
            continue
        run = runner(
            [sys.executable, __file__, str(i)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=40,
        )
        results[name] = run.returncode == 1 and ("FAILED " + test) in run.stdout
        if not results[name]:
            print((run.stdout + run.stderr)[-1500:], file=sys.stderr)
    report = {
        "baseline_ok": baseline_ok,
        "baseline_failures": baseline_failures,
        "killed": sum(results.values()),
        "total": len(results),
        "per_engine": results,
    }
    return report, (0 if baseline_ok and all(results.values()) else 1)


def main():
    if len(sys.argv) == 2:
        import pytest
        sys.path.insert(0, str(ROOT))
        name, old, new, test = MUTANTS[int(sys.argv[1])]
        mod = importlib.import_module("chimera_tp.platform.frontier."+name)
        source = Path(mod.__file__).read_text(encoding="utf-8")
        if old not in source:
            raise RuntimeError("mutation site changed")
        exec(compile(source.replace(old, new, 1), mod.__file__, "exec"), mod.__dict__)
        return pytest.main(["-q", test, "--tb=line"])
    report, code = run_mutations()
    print(json.dumps(report))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
