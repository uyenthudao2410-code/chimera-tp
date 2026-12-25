"""No provider defaults or implicit changes to a live conversation."""
import copy
import json
from fractions import Fraction

import pytest

from scripts.nano_prefix_audit import audit, break_even, capsule


def test_size_inventory_never_modifies_a_tool_and_reports_unknown_calls():
    tools = [
        {"name": "read", "description": "read", "inputSchema": {"type": "object"}},
        {"name": "edit", "description": "edit", "inputSchema": {"type": "object"}},
    ]
    old = copy.deepcopy(tools)
    snapshot = audit(tools, {"read": 1})
    assert tools == old
    assert snapshot["tools"] == 2
    assert snapshot["rows"][1]["calls"] is None
    assert snapshot["bytes"] == len(json.dumps(tools).encode())
    assert snapshot["tokens"] is None and not snapshot["disabled"]
    assert not snapshot["defer_candidates"]
    assert audit(tools, {"edit": 0})["defer_candidates"] == ["edit"]
    with pytest.raises(ValueError):
        audit(tools, {"read": -1})


def test_cold_rebuild_first_then_cache_arithmetic_and_no_crossover():
    metric = break_even(prefix=1000, cached=950, fresh=250, cached_rate_ppm=100000, rebuild=25)
    # keep(t) = 145t; fresh(t) = 275 + 25(t-1). Ties keep the current session.
    assert metric["first_turn"] == 3
    assert metric["keep_each"] == 145 and metric["fresh_first"] == 275
    assert break_even(prefix=100, cached=100, fresh=10, cached_rate_ppm=0, rebuild=0)["first_turn"] is None
    assert break_even(prefix=100, cached=100, fresh=20, cached_rate_ppm=1000000, rebuild=0)["first_turn"] == 1
    assert break_even(prefix=100, cached=0, fresh=25, cached_rate_ppm=1000000, rebuild=225)["first_turn"] == 4
    assert break_even(prefix=100, cached=None, fresh=25, cached_rate_ppm=0, rebuild=0)["status"] == "unknown"
    for params in (dict(cached=101), dict(fresh=-1), dict(cached_rate_ppm=-1),
                   dict(cached_rate_ppm=1000001), dict(prefix=False), dict(rebuild=2.5)):
        fixed = dict(prefix=100, cached=10, fresh=20, cached_rate_ppm=100000, rebuild=1)
        with pytest.raises(ValueError):
            break_even(**{**fixed, **params})


def test_advisory_matches_brute_force_with_exact_fraction():
    for current in (1, 10, 35, 99):
        for cached in (0, current // 2, current):
            for rebuilt in (0, 1, 7, 80, 140):
                for ppm in (0, 100000, 333333, 1000000):
                    estimate = break_even(prefix=current, cached=cached, fresh=rebuilt,
                                          cached_rate_ppm=ppm, rebuild=31)
                    rate = Fraction(ppm, 1000000)
                    gap = estimate["first_turn"]
                    def saves(turn):
                        return rebuilt + 31 + (turn - 1) * rebuilt * rate < turn * (current - cached + cached * rate)
                    if gap is None:
                        assert not any(saves(t) for t in (1, 1000, 10**12))
                    else:
                        assert gap >= 1 and saves(gap)
                        assert gap == 1 or not saves(gap - 1)


def test_signal_is_local_numeric_and_bounded_including_escaped_unicode():
    metric = break_even(prefix=1000, cached=0, fresh=5, cached_rate_ppm=300000, rebuild=1)
    args = {"goal": "Đối chiếu ✨" * 999, "next": "Kiểm tra", "note": "secret"}
    old = copy.deepcopy(args)
    data = capsule(metric, remaining=1, **args)
    assert args == old
    assert len(json.dumps(data).encode()) <= 2000
    assert data["action"] == "suggest_handoff"
    assert "secret" not in str(data) and data["truncated"]
    assert capsule(metric, remaining=0)["action"] == "keep"
    assert capsule({"first_turn": None, "status": "unknown"}, remaining=10)["action"] == "insufficient_evidence"
