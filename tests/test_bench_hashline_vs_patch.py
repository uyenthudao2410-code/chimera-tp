"""Unit & regression tests for scripts/bench_hashline_vs_patch.py (Wave 2 Layer 3)."""
from __future__ import annotations

import json
from pathlib import Path

from scripts import bench_hashline_vs_patch as bhl


def test_build_scenarios_has_20_diverse_cases():
    scenarios = bhl.build_scenarios()
    assert len(scenarios) == 20
    ids = [s.scenario_id for s in scenarios]
    assert len(set(ids)) == 20
    langs = {s.language for s in scenarios}
    assert langs == {"python", "javascript", "json", "csharp"}
    cats = {s.category for s in scenarios}
    assert cats >= {
        "duplicate_lines",
        "whitespace_crlf_drift",
        "indentation_drift",
        "multiline_block",
        "stale_concurrent_mod",
        "missing_or_corrupt_anchor",
    }


def test_real_7hh_hashline_beats_standard_patch_with_zero_silent_corruptions(tmp_path: Path):
    out_json = tmp_path / "hashline_ab.json"
    rc = bhl.main(["--runs", "3", "--json-out", str(out_json)])
    assert rc == 0
    assert out_json.is_file()

    report = json.loads(out_json.read_text(encoding="utf-8"))
    assert report["scenario_count"] == 20
    assert report["runs_per_scenario"] == 3

    std = report["summary"]["standard_exact_patch"]
    hl = report["summary"]["hashline_7hh_anchor"]
    cmp = report["summary"]["comparison"]

    # Real 7#hh Hashline must achieve 20/20 pass@1 AND 20/20 pass^3 with ZERO silent corruptions!
    assert hl["pass_at_1"] == 20
    assert hl["pass_pow_k"] == 20
    assert hl["silent_corruption_count"] == 0

    # Standard exact patch fails on duplicate lines, CRLF/whitespace drift, indentation drift, and stale concurrent edits
    assert std["pass_pow_k"] < hl["pass_pow_k"]
    assert std["silent_corruption_count"] > 0
    assert cmp["silent_corruptions_prevented"] > 0

    # Multi-line block edits achieve substantial byte/token savings when eliminating `old` echo
    assert cmp["multiline_payload_bytes_saved"] > 0
    assert cmp["multiline_payload_bytes_saved_pct"] >= 20.0
    assert hl["p95_ms"] >= 0.0
