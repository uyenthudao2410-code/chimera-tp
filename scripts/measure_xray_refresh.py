"""Compare X-Ray edit correctness and refresh cost in isolated Python processes."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time


def child(package: Path, tree: Path, mode: str, edits: int) -> dict:
    sys.path.insert(0, str(package))
    from chimera_tp.omega_spine import csharp_xray as xray

    assert Path(xray.__file__).resolve().is_relative_to(package)
    leaf = tree / "xray_fixture.py"
    symbol = "chimera_refresh_measurement_leaf"

    def change(number):
        leaf.write_text(f"def {symbol}():\n    return '{'X' * number}'\n", encoding="utf-8")

    def query():
        result = xray.surgical_bundle(tree, symbol)
        return result["definitions"][0]["body"]

    change(1)
    assert "return 'X'" in query()
    hit_times, refresh_times, correct = [], [], []
    for n in range(2, edits + 2):
        t0 = time.perf_counter()
        query()
        hit_times.append(1000 * (time.perf_counter() - t0))
        change(n)
        t0 = time.perf_counter()
        if mode == "rebuild":
            # Retain parsed outlines. Drop only the old repository snapshot
            # to obtain valid output with a pre-refresh implementation.
            with xray._REPO_CACHE_LOCK:
                xray._REPO_CACHE.clear()
        body = query()
        refresh_times.append(1000 * (time.perf_counter() - t0))
        correct.append(f"return '{'X' * n}'" in body)
    return {
        "module_sha256": hashlib.sha256(Path(xray.__file__).read_bytes()).hexdigest(),
        "correct": sum(correct),
        "edits": edits,
        "median_edit_ms": round(median(refresh_times), 3),
        "median_unchanged_ms": round(median(hit_times), 3),
        "edit_ms": [round(value, 3) for value in refresh_times],
    }


def benchmark(baseline: Path, candidate: Path, edits: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="chimera-xray-ab-") as tmp:
        tree = Path(tmp).resolve()
        # All workers inspect the same copy of real source, never the live tree.
        shutil.copytree(
            candidate / "chimera_tp",
            tree / "chimera_tp",
            ignore=shutil.ignore_patterns("__pycache__", "_bin", "*.dll", "*.so", "*.pyc", "*.ptx"),
        )
        files = list(tree.rglob("*.py"))
        if len(files) < 150:
            raise ValueError("need at least 150 Python files to exercise the snapshot cache")
        report = {"python_files": len(files), "source_bytes": sum(p.stat().st_size for p in files)}
        for label, root, mode in (
            ("baseline", baseline, "normal"),
            ("baseline_rebuild", baseline, "rebuild"),
            ("candidate", candidate, "normal"),
        ):
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-S", __file__, "--child",
                 str(root), str(tree), mode, str(edits)],
                capture_output=True, text=True, timeout=120,
            )
            if result.returncode:
                raise RuntimeError(result.stderr[-1000:])
            report[label] = json.loads(result.stdout)
        if report["baseline"]["module_sha256"] == report["candidate"]["module_sha256"]:
            raise ValueError("identical X-Ray modules")
        if any(report[name]["correct"] != edits for name in ("candidate", "baseline_rebuild")):
            raise AssertionError(report)
        return report


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        print(json.dumps(child(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], int(sys.argv[5]))))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--baseline", type=Path, required=True)
        parser.add_argument("--candidate", type=Path, default=Path(__file__).resolve().parents[1])
        parser.add_argument("--edits", type=int, choices=range(3, 51), default=12)
        args = parser.parse_args()
        print(json.dumps(benchmark(args.baseline.resolve(), args.candidate.resolve(), args.edits)))
