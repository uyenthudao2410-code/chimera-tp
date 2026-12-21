"""Recompute expected answers from the tracked input files, outside the server.

This checker deliberately uses ast.walk, re.findall and direct per-file reads.
It does not import any new Chimera execution, scanning or caching code.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import warnings
from pathlib import Path

from .batch_dispatch import select_files
from .source_audit import audit, check
from .source_sequence import compare


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def measure(name, data):
    if name.lower().endswith(".py"):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                tree = ast.parse(data)
            except (SyntaxError, ValueError, UnicodeError):
                count = -1
            else:
                count = sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                            for n in ast.walk(tree))
    else:
        count = len(re.findall(rb"\b(?:class|function|const|export|import|interface)\s+", data))
    return hashlib.sha256(data).digest(), count, data.count(b"\n")


class Reference:
    def __init__(self, root):
        self.paths, size = select_files(root, 1024**2)
        self.name = root.name
        self.blobs = {p: (root / p).read_bytes() for p in self.paths}
        check(sum(map(len, self.blobs.values())) == size, "source length changed")
        self.size = size
        self.facts = {p: measure(p, data) for p, data in self.blobs.items()}
        eligible = sorted((len(d), p) for p, d in self.blobs.items() if len(d) < 261800)
        _, self.edited = eligible[len(eligible) // 2]
        self.answers = {}

    def selection(self, mode, i, row, j):
        if i < 0:
            return self.paths
        if mode == "series":
            removed = row["excluded"][j]
            return [p for k, p in enumerate(self.paths) if k not in removed]
        if mode in ("subset", "mini"):
            n = len(self.paths)
            pos = i % n
            stride = i // n
            if mode == "mini":
                include = (pos, (pos + 1) % n, (pos + stride + 2) % n)
                return [p for k, p in enumerate(self.paths) if k in include]
            removed = (pos, (pos + stride + 1) % n)
            return [p for k, p in enumerate(self.paths) if k not in removed]
        return self.paths

    def answer(self, selected, last_edit):
        key = (tuple(selected), last_edit)
        if key not in self.answers:
            entries = self.facts
            if last_edit is not None:
                p = self.edited
                i = last_edit
                if p.lower().endswith(".py"):
                    extra = "\n\ndef measured_change_%d():\n    return %d\n" % (i, i)
                else:
                    extra = "\nfunction measured_change_%d() { return %d }\n" % (i, i)
                entries = dict(entries)
                entries[p] = measure(p, self.blobs[p] + extra.encode())
            code, symbols, lines = zip(*(entries[p] for p in selected), strict=True)
            self.answers[key] = dict(content=hashlib.sha256(b"".join(code)).hexdigest(),
                                     symbols=sum(symbols), lf=sum(lines), files=len(selected))
        return self.answers[key]


def validate_rows(references, report, mode):
    n = len(report["projects"])
    check(n in (4, 5) and len(references) >= n, "missing project")
    for info, ref in zip(report["projects"], references[:n], strict=True):
        check(info["name"] == ref.name and info["files"] == len(ref.paths) and info["bytes"] == ref.size,
              "source selection not reproducible")
    comparisons = 0
    observed = [None] * n
    sequence = mode == "series"
    rows = report["rows"] if sequence else [report["initial"], *report["trials"]]
    for row in rows:
        i = row["index"]
        if mode in ("edit", "verified_edit") and i >= 0:
            observed[i % n] = i
        for j, project in enumerate(references[:n]):
            paths = project.selection(mode, i, row, j)
            if "selection" in row:
                check(digest(paths) == row["selection"][j], f"file list mismatch in {mode} query {i}")
            answer = project.answer(paths, observed[j])
            outputs = [row] if sequence else [row["v3"], row["v4"]]
            for result in outputs:
                actual = result["projects"][j]
                check(all(actual[key] == answer[key] for key in answer),
                      f"source mismatch in {mode} query {i}, {project.name}")
            comparisons += 1
    return comparisons


def read(path):
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def evaluate(directory, references):
    files = sorted(directory.glob("source_20261221_v4_*.json"))
    check(files, "no paired trials")
    reports = []
    total = 0
    for path in files:
        data = read(path)
        check(data["schema"] == 2, "requires analysis details")
        check(data["summary"] == audit(data), "unexpected summary")
        total += validate_rows(references, data, data["mode"])
        reports.append(path.name)
    series = []
    long_runs = sorted(directory.glob("source_20261221_series_*_v3.json"))
    long_runs.extend(sorted(directory.glob("source_20261221_wheel_*_v3.json")))
    long_runs.extend(sorted(directory.glob("source_20261221_clean_*_v3.json")))
    for path in long_runs:
        other = path.with_name(path.name.replace("_v3.json", "_v4.json"))
        old, current = read(path), read(other)
        summary = compare(old, current)
        summary["dataset"] = path.name.removesuffix("_v3.json")
        if "_clean_" in path.name:
            check(old.get("setup") == current.get("setup") == "reuse_command", "wrong client")
        if "_wheel_" in path.name or "_clean_" in path.name:
            for arm in (old, current):
                stamp = arm["wheel"]
                check(stamp["isolated"] is True and stamp["loaded_modules"] > 0
                      and re.fullmatch("[0-9a-f]{64}", stamp["sha256"]), "wheel isolation")
            check(old["wheel"]["sha256"] != current["wheel"]["sha256"], "identical wheels")
        count = validate_rows(references, old, "series")
        check(count == validate_rows(references, current, "series"), "missing arm")
        total += count
        # Both include all selection and request construction, network calls,
        # startup of worker processes, and client/server processing.
        for arm in (old, current):
            timings = [row["ns"] for row in arm["rows"]]
            summary[arm["variant"]]["other_ms"] = round((arm["wall_ns"] - sum(timings)) / 1e6, 3)
        series.append(summary)
        reports.extend([path.name, other.name])
    check(len(reports) == len(set(reports)), "repeated report")
    for pattern in ("source_20261221_series_*_v4.json", "source_20261221_wheel_*_v4.json",
                    "source_20261221_clean_*_v4.json"):
        check(all(p.name in reports for p in directory.glob(pattern)), "missing baseline")
    return dict(reports=reports, project_comparisons=total,
                matched_source_outputs=total * 2, series=series)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", type=Path, nargs="+")
    parser.add_argument("--reports", type=Path, default=Path("docs/reports"))
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out and args.out.exists():
        parser.error("choose a new result file")
    references = [Reference(p.resolve(strict=True)) for p in args.roots]
    verification = evaluate(args.reports, references)
    verification["projects"] = [
        dict(name=ref.name, bytes=ref.size,
             manifest_sha256=digest(ref.paths), **ref.answer(ref.paths, None))
        for ref in references
    ]
    if args.out:
        with args.out.open("x", encoding="utf-8") as f:
            json.dump(verification, f, indent=2)
            f.write("\n")
    print(len(verification["reports"]), "files,", verification["matched_source_outputs"],
          "source responses validated across", verification["project_comparisons"], "comparisons")


if __name__ == "__main__":
    main()
