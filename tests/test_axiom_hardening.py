"""Hardening tests for guarded_cas publish fallback, mutation baseline gate, and concolic prover bounds."""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
import errno
import importlib.util
import os
from pathlib import Path
import random
import threading
import time
from types import SimpleNamespace

import pytest

from chimera_tp.platform import guarded_cas
from chimera_tp.platform.frontier import concolic_prover


ROOT = Path(__file__).resolve().parents[1]


def _load_mutation_script():
    script_path = ROOT / "scripts" / "check_transcendence_mutations.py"
    spec = importlib.util.spec_from_file_location("check_transcendence_mutations", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_guarded_cas_publish_hardlink_fallback_errors(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    errors = [
        PermissionError(errno.EACCES, "Access is denied"),
        OSError(errno.EXDEV, "Invalid cross-device link"),
        OSError(getattr(errno, "ENOTSUP", errno.EPERM), "Operation not supported"),
    ]
    for idx, err in enumerate(errors):
        payload = f"cas-hardlink-fallback-payload-{idx}".encode("utf-8")
        digest = guarded_cas._cas_id(payload)

        def fail_link(src, dst, _err=err):
            raise _err

        monkeypatch.setattr(guarded_cas.os, "link", fail_link)
        guarded_cas._publish(root, digest, payload)
        obj_path = guarded_cas._object(root, digest)
        assert obj_path.is_file()
        assert guarded_cas._read(obj_path, digest, len(payload)) == payload
        stray = list(obj_path.parent.glob(".cas-*"))
        assert stray == []


def test_guarded_cas_publish_concurrent_threads_same_digest_under_link_denial(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    payload = b"concurrent-immutable-cas-object-" * 64
    digest = guarded_cas._cas_id(payload)
    real_replace = os.replace
    barrier = threading.Barrier(12)
    replace_races = 0
    race_lock = threading.Lock()

    def deny_link(src, dst):
        raise PermissionError(errno.EACCES, "WinError 5 simulated hardlink denial")

    def racing_replace(src, dst):
        nonlocal replace_races
        if Path(dst).exists():
            with race_lock:
                replace_races += 1
            raise PermissionError(errno.EACCES, "WinError 5 simulated replace race")
        return real_replace(src, dst)

    monkeypatch.setattr(guarded_cas.os, "link", deny_link)
    monkeypatch.setattr(guarded_cas.os, "replace", racing_replace)

    def worker(_):
        barrier.wait(timeout=5)
        guarded_cas._publish(root, digest, payload)
        return guarded_cas._read(guarded_cas._object(root, digest), digest, len(payload))

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(worker, range(12)))

    assert all(r == payload for r in results)
    obj_path = guarded_cas._object(root, digest)
    assert guarded_cas._read(obj_path, digest, len(payload)) == payload
    assert list(obj_path.parent.glob(".cas-*")) == []


def test_guarded_cas_publish_preserves_integrity_and_reraises_on_missing_target(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    payload = b"verified-content-block"
    digest = guarded_cas._cas_id(payload)
    obj_path = guarded_cas._object(root, digest)

    # Case 1: target appears with corrupted bytes right before fallback runs.
    def link_denied_with_corrupt_target(src, dst):
        Path(dst).write_bytes(b"X" * len(payload))
        raise PermissionError(errno.EACCES, "link denied")

    monkeypatch.setattr(guarded_cas.os, "link", link_denied_with_corrupt_target)
    with pytest.raises(ValueError, match="cas_object_corrupt"):
        guarded_cas._publish(root, digest, payload)
    assert list(obj_path.parent.glob(".cas-*")) == []

    # Case 2: both os.link and os.replace fail when target does not exist -> must raise.
    obj_path.unlink()

    def deny_link(src, dst):
        raise PermissionError(errno.EACCES, "link denied")

    def fail_replace(src, dst):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(guarded_cas.os, "link", deny_link)
    monkeypatch.setattr(guarded_cas.os, "replace", fail_replace)
    with pytest.raises(OSError, match="No space left on device"):
        guarded_cas._publish(root, digest, payload)
    assert not obj_path.exists()
    assert list(obj_path.parent.glob(".cas-*")) == []


def test_guarded_cas_object_handles_win32_extended_prefix_and_rejects_escape(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    digest = guarded_cas._cas_id(b"win32-prefix-check")
    expected = root / "objects" / digest[:2] / digest
    if os.name == "nt":
        real_resolve = Path.resolve

        def prefixed_resolve(self, strict=False):
            if self == expected:
                return Path("\\\\?\\" + str(self))
            return real_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", prefixed_resolve)
        assert guarded_cas._object(root, digest) == expected

        def escaped_resolve(self, strict=False):
            if self == expected:
                return Path("\\\\?\\" + str(root / "escaped" / digest))
            return real_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", escaped_resolve)
        with pytest.raises(ValueError, match="unsafe_cas_path"):
            guarded_cas._object(root, digest)
    else:
        assert guarded_cas._object(root, digest) == expected


def test_mutation_harness_fails_closed_on_baseline_failure():
    mod = _load_mutation_script()
    failing_test = mod.SYSTEMS + "test_reuse_cross_process_and_verified_import"
    mutant_calls = []

    def fake_runner(cmd, **kwargs):
        if "-m" in cmd and "pytest" in cmd:
            tests = [arg for arg in cmd if "::" in arg]
            if failing_test in tests:
                return SimpleNamespace(returncode=1, stdout=f"FAILED {failing_test}\n", stderr="PermissionError")
            out = "\n".join(f"{t} PASSED [100%]" for t in tests) + "\n"
            return SimpleNamespace(returncode=0, stdout=out, stderr="")
        idx = int(cmd[-1])
        mutant_calls.append(idx)
        _, _, _, test = mod.MUTANTS[idx]
        return SimpleNamespace(returncode=1, stdout=f"FAILED {test}\n", stderr="")

    report, code = mod.run_mutations(runner=fake_runner)
    assert code == 1
    assert report["baseline_ok"] is False
    assert failing_test in report["baseline_failures"]
    assert report["per_engine"]["maxwell_demon"] is False
    assert report["killed"] == len(mod.MUTANTS) - 1
    assert report["total"] == len(mod.MUTANTS)
    maxwell_idx = [i for i, row in enumerate(mod.MUTANTS) if row[0] == "maxwell_demon"][0]
    assert maxwell_idx not in mutant_calls


def test_mutation_harness_rejects_skipped_baseline_and_accepts_full_pass():
    mod = _load_mutation_script()
    skipped_test = mod.MATH + "test_sheaf_cycle_faces_and_witness"

    def skipped_runner(cmd, **kwargs):
        if "-m" in cmd and "pytest" in cmd:
            tests = [arg for arg in cmd if "::" in arg]
            lines = [f"{t} {'SKIPPED' if t == skipped_test else 'PASSED'}" for t in tests]
            return SimpleNamespace(returncode=0, stdout="\n".join(lines) + "\n", stderr="")
        _, _, _, test = mod.MUTANTS[int(cmd[-1])]
        return SimpleNamespace(returncode=1, stdout=f"FAILED {test}\n", stderr="")

    report, code = mod.run_mutations(runner=skipped_runner)
    assert code == 1
    assert report["baseline_ok"] is False
    assert skipped_test in report["baseline_failures"]
    assert report["per_engine"]["sheaf_cohomology"] is False

    def passing_runner(cmd, **kwargs):
        if "-m" in cmd and "pytest" in cmd:
            tests = [arg for arg in cmd if "::" in arg]
            return SimpleNamespace(
                returncode=0,
                stdout="\n".join(f"{t} PASSED [100%]" for t in tests) + "\n",
                stderr="",
            )
        _, _, _, test = mod.MUTANTS[int(cmd[-1])]
        return SimpleNamespace(returncode=1, stdout=f"FAILED {test}\n", stderr="")

    ok_report, ok_code = mod.run_mutations(runner=passing_runner)
    assert ok_code == 0
    assert ok_report["baseline_ok"] is True
    assert ok_report["baseline_failures"] == {}
    assert ok_report["killed"] == ok_report["total"] == len(mod.MUTANTS)
    assert all(ok_report["per_engine"].values())


def test_concolic_prover_mod_bitand_floordiv_div_counterexamples():
    cases = [
        (
            "def f(x):\n    return 1 / (x % 10000 - 7777)\n",
            {"x": [0, 20000]},
            "ZeroDivisionError",
            lambda x: x % 10000 == 7777,
        ),
        (
            "def f(x):\n    assert (x & 16383) != 12345\n    return x\n",
            {"x": [0, 30000]},
            "AssertionError",
            lambda x: (x & 16383) == 12345,
        ),
        (
            "def f(x):\n    return 1 / (x // 100 - 137)\n",
            {"x": [0, 20000]},
            "ZeroDivisionError",
            lambda x: x // 100 == 137,
        ),
        (
            "def f(x):\n    return 1 / (x / 100 - 137)\n",
            {"x": [0, 20000]},
            "ZeroDivisionError",
            lambda x: x == 13700,
        ),
        (
            "def f(x):\n    if x > 10000:\n        return 1 / (x % 10000 - 7777)\n    return 0\n",
            {"x": [0, 20000]},
            "ZeroDivisionError",
            lambda x: x == 17777,
        ),
        (
            "def f(x):\n    return 1 / ((x & 16383) - 12345)\n",
            {"x": [0, 30000]},
            "ZeroDivisionError",
            lambda x: (x & 16383) == 12345,
        ),
        (
            "def f(x):\n    return 1 / (x % 10000 - 7777)\n",
            {"x": [-20000, 0]},
            "ZeroDivisionError",
            lambda x: x % 10000 == 7777,
        ),
    ]
    for source, domains, expected_exc, predicate in cases:
        t0 = time.perf_counter()
        result = concolic_prover.check(source, "f", domains, max_ms=50)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert result["ok"] is False
        assert result["status"] == "counterexample", result
        assert result["violation"] == expected_exc
        assert predicate(result["inputs"]["x"]), result
        assert result["probes"] < 200, result
        assert elapsed_ms < 25.0, f"expected fast pruning, took {elapsed_ms:.2f}ms"


def test_concolic_prover_proves_safe_modular_bitwise_and_division():
    safe_cases = [
        ("def f(x):\n    return 1 / ((x % 100) + 1)\n", {"x": [0, 100000]}),
        ("def f(x):\n    assert (x & 255) < 256\n    return x & 255\n", {"x": [-100000, 100000]}),
        ("def f(x):\n    assert (x & 0xFF00) != 0x00FF\n    return x\n", {"x": [0, 100000]}),
        ("def f(x):\n    return 1 / ((x // 100) + 1)\n", {"x": [0, 100000]}),
        ("def f(x):\n    return 1 / ((x / 10) + 1)\n", {"x": [0, 100000]}),
    ]
    for source, domains in safe_cases:
        result = concolic_prover.check(source, "f", domains, max_ms=50)
        assert result["ok"] is True, result
        assert result["status"] == "covered_declared_paths", result
        assert result["probes"] <= 10, result


def test_concolic_prover_interval_and_pruning_soundness():
    rng = random.Random(20261202)
    ops = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.BitAnd)
    for _ in range(800):
        a_lo = rng.randint(-30, 30)
        a_hi = a_lo + rng.randint(0, 20)
        b_lo = rng.randint(-30, 30)
        b_hi = b_lo + rng.randint(0, 20)
        box = {"x": (a_lo, a_hi), "y": (b_lo, b_hi)}
        op = rng.choice(ops)
        expr = (op, "x", "y") if rng.random() < 0.5 else (op, "x", b_lo)
        bounds = concolic_prover._bounds(expr, box)
        if bounds is None:
            continue
        lo, hi = bounds
        assert lo <= hi
        for _ in range(15):
            val = concolic_prover._value(expr, {"x": rng.randint(a_lo, a_hi), "y": rng.randint(b_lo, b_hi)})
            assert lo <= val <= hi

    for _ in range(600):
        a_lo = rng.randint(-40, 40)
        a_hi = a_lo + rng.randint(0, 25)
        box = {"x": (a_lo, a_hi)}
        mask = rng.choice((0, 1, 7, 15, 255, 0x5555, 0xAAAA, -1, -3))
        divisor = rng.choice((1, 2, 3, 7, 10, -3, -7))
        const = rng.randint(-15, 15)
        kind = rng.randrange(4)
        if kind == 0:
            expr = (ast.Eq, (ast.BitAnd, "x", mask), const)
        elif kind == 1:
            expr = (ast.Eq, (ast.Sub, (ast.BitAnd, "x", mask), const), 0)
        elif kind == 2:
            expr = (ast.Eq, (ast.Mod, "x", divisor), const)
        else:
            expr = (ast.Eq, (ast.Sub, (ast.Mod, "x", divisor), const), 0)
        for truth in (True, False):
            if not concolic_prover._possible(expr, truth, box):
                for xv in range(a_lo, a_hi + 1):
                    assert bool(concolic_prover._value(expr, {"x": xv})) != truth
