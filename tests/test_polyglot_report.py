"""Offline checks for the archived v46j measurements and their rejection gates."""
import json
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "docs/reports/CHIMERA_POLYGLOT_WORKER_2026-12-14.json"


@pytest.fixture(scope="module")
def checks():
    return runpy.run_path(str(ROOT / "scripts/verify_polyglot_report.py"))


@pytest.fixture
def evidence():
    return json.loads(REPORT.read_text(encoding="utf-8"))


def test_release_report(checks, evidence):
    checks["verify"](evidence)


@pytest.mark.parametrize("host", ["win", "linux"])
@pytest.mark.parametrize("field", ["rss", "peak", "private", "repos", "hits"])
def test_memory_and_availability_gates_cannot_be_hidden_by_recomputing_the_summary(
        checks, evidence, host, field):
    observed = evidence["residency"]["final"][host]
    limits = {"rss": 60 if host == "linux" else 80, "peak": 80,
              "private": 50 if host == "linux" else 100, "repos": 0, "hits": 0}
    observed["rows"][55][field] = limits[field]
    observed["summary"] = checks["summarize"](observed["rows"])
    with pytest.raises(ValueError, match=f"{host} sample 55"):
        checks["verify"](evidence)


@pytest.mark.parametrize("host", ["win", "linux"])
@pytest.mark.parametrize("fault", ["input", "verdict", "proof", "suite", "repeat"])
def test_worker_and_dependency_gates(checks, evidence, host, fault):
    poly = evidence["polyglot"]
    if fault == "input":
        evidence["workers"][host]["rows"][0]["input_sha256"] = "0" * 64
    elif fault == "verdict":
        poly["core"]["cycle"][host][0]["ok"] = True
    elif fault == "proof":
        poly["node"]["direct"][host][0]["cache_hit"] = True
    elif fault == "suite":
        poly["batch"][host]["rows"][1]["rows"][-1]["tests"].pop()
    else:
        evidence["replay"][host]["rows"][0]["cached_ms"].pop()
    with pytest.raises(ValueError):
        checks["verify"](evidence)
