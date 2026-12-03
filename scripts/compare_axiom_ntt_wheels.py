"""Compare the same wildcard search in two local CHIMERA wheels on the current host."""

import argparse
import hashlib
import json
import platform
import re
import statistics
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path


PATTERN = "chimera_????_v?"
TEXT = "def chimera_node_v1(x): return x\n" * 60 + "def chimera_APEX_v9(x): return x\n" + "pass\n" * 20
LONG_WILDCARD_PATTERN = ("a?" * 127) + "bb"
LONG_WILDCARD_TEXT = ("a" * 1022 + "bb") * 64
MATCHER = "chimera_tp/platform/frontier/hijack_engines.py"


def _compile_wildcard_regex(pattern, wildcard="?"):
    body = "".join("." if ch == wildcard else re.escape(ch) for ch in pattern)
    return re.compile(f"(?={body})", flags=re.DOTALL)


def _measure_workload(matcher_fn, corpus, pattern, repeats, *, case_kind, copies=None):
    # A lookahead includes overlapping matches, and DOTALL gives '?' its intended newline semantics.
    regex = _compile_wildcard_regex(pattern)
    oracle = [m.start() for m in regex.finditer(corpus)]
    if matcher_fn(corpus, pattern) != oracle:
        raise ValueError(f"warm-up differed from the independent expression ({case_kind})")
    samples = []
    for _ in range(repeats):
        start = time.perf_counter_ns()
        hits = matcher_fn(corpus, pattern)
        samples.append(time.perf_counter_ns() - start)
        if hits != oracle:
            raise ValueError(f"measured result differed from the independent expression ({case_kind})")
    re_samples = []
    for _ in range(repeats):
        start = time.perf_counter_ns()
        re_hits = [m.start() for m in regex.finditer(corpus)]
        re_samples.append(time.perf_counter_ns() - start)
        if re_hits != oracle:
            raise ValueError(f"regex result differed from oracle ({case_kind})")
    row = dict(
        case_kind=case_kind,
        chars=len(corpus),
        pattern_len=len(pattern),
        wildcard_count=pattern.count("?"),
        matches=len(oracle),
        samples_ns=samples,
        python_re_samples_ns=re_samples,
    )
    if copies is not None:
        row["copies"] = copies
    return row


def measure(package_dir, copies, repeats):
    sys.path.insert(0, str(package_dir))
    from chimera_tp.platform.frontier import hijack_engines

    if Path(hijack_engines.__file__).resolve() != (package_dir / MATCHER).resolve():
        raise RuntimeError("matcher was imported from a different package")
    short_results = [
        _measure_workload(
            hijack_engines.ntt_wildcard_match,
            TEXT * count,
            PATTERN,
            repeats,
            case_kind="short_literal_anchored",
            copies=count,
        )
        for count in copies
    ]
    adversarial_results = [
        _measure_workload(
            hijack_engines.ntt_wildcard_match,
            LONG_WILDCARD_TEXT,
            LONG_WILDCARD_PATTERN,
            repeats,
            case_kind="long_dense_wildcard",
        )
    ]
    return dict(cases=short_results, adversarial_cases=adversarial_results)


def prepare(wheel, destination):
    with zipfile.ZipFile(wheel) as archive:
        module_digest = hashlib.sha256(archive.read(MATCHER)).hexdigest()
        for member in archive.infolist():
            parts = Path(member.filename).parts
            if parts and parts[0] == "chimera_tp" and ".." not in parts and not member.is_dir():
                archive.extract(member, destination)
    return dict(wheel=wheel.name, sha256=hashlib.sha256(wheel.read_bytes()).hexdigest(),
                matcher_sha256=module_digest)


def _summarize_case(rows_by_label, variants):
    sample_row = next(iter(rows_by_label.values()))[0]
    case = dict(
        case_kind=sample_row["case_kind"],
        chars=sample_row["chars"],
        pattern_len=sample_row["pattern_len"],
        wildcard_count=sample_row["wildcard_count"],
        matches=sample_row["matches"],
    )
    if "copies" in sample_row:
        case["copies"] = sample_row["copies"]
    re_samples = []
    for label in variants:
        rows = rows_by_label[label]
        samples = [v for row in rows for v in row["samples_ns"]]
        case[label] = dict(median_ms=statistics.median(samples) / 1e6, samples_ns=samples)
        re_samples.extend(v for row in rows for v in row["python_re_samples_ns"])
    re_median_ms = statistics.median(re_samples) / 1e6
    case["python_re"] = dict(median_ms=re_median_ms, samples_ns=re_samples)
    if "before" in case and "after" in case:
        case["speedup"] = case["before"]["median_ms"] / case["after"]["median_ms"]
        ntt_ms = case["after"]["median_ms"]
    else:
        ntt_ms = case["local"]["median_ms"]
    case["ntt_vs_python_re_speedup"] = re_median_ms / ntt_ms
    case["python_re_vs_ntt_speedup"] = ntt_ms / re_median_ms
    case["winner"] = "ntt" if ntt_ms < re_median_ms else "python_re"
    return case


def compare(before, after, copies, repeats):
    variants = {"before": before, "after": after}
    visits = ("before", "after", "after", "before")
    with tempfile.TemporaryDirectory(prefix="chimera-local-wheel-ab-") as tmp:
        root = Path(tmp)
        packages = {label: prepare(wheel, root / label) for label, wheel in variants.items()}
        measurements = {label: [] for label in variants}
        for label in visits:
            command = [
                sys.executable, "-I", "-S", str(Path(__file__).resolve()), "--worker", str(root / label),
                "--repeats", str(repeats), "--copies", *(str(count) for count in copies),
            ]
            measurements[label].append(json.loads(subprocess.check_output(command, text=True, timeout=240)))

    cases = [
        _summarize_case({label: [visit["cases"][index] for visit in measurements[label]] for label in variants}, variants)
        for index in range(len(copies))
    ]
    adversarial_cases = [
        _summarize_case(
            {label: [visit["adversarial_cases"][index] for visit in measurements[label]] for label in variants},
            variants,
        )
        for index in range(len(measurements["after"][0]["adversarial_cases"]))
    ]
    return dict(
        ok=True,
        utc=datetime.now(timezone.utc).isoformat(),
        host=platform.platform(),
        python=platform.python_version(),
        packages=packages,
        order=list(visits),
        warmups_per_process_and_case=1,
        cases=cases,
        adversarial_cases=adversarial_cases,
        summary=dict(
            short_literal_anchored_winner=cases[-1]["winner"] if cases else None,
            long_dense_wildcard_winner=adversarial_cases[0]["winner"] if adversarial_cases else None,
        ),
    )


def measure_local(copies, repeats):
    repo_root = Path(__file__).resolve().parents[1]
    raw = measure(repo_root, copies, repeats)
    cases = [_summarize_case({"local": [row]}, ("local",)) for row in raw["cases"]]
    adversarial_cases = [_summarize_case({"local": [row]}, ("local",)) for row in raw["adversarial_cases"]]
    return dict(
        ok=True,
        utc=datetime.now(timezone.utc).isoformat(),
        host=platform.platform(),
        python=platform.python_version(),
        mode="local",
        package_dir=str(repo_root),
        warmups_per_process_and_case=1,
        cases=cases,
        adversarial_cases=adversarial_cases,
        summary=dict(
            short_literal_anchored_winner=cases[-1]["winner"] if cases else None,
            long_dense_wildcard_winner=adversarial_cases[0]["winner"] if adversarial_cases else None,
        ),
    )


def _format_case_line(case):
    re_ms = case["python_re"]["median_ms"]
    if "before" in case and "after" in case:
        return (
            f"[{case['case_kind']}] {case['chars']} chars, m={case['pattern_len']} "
            f"(wildcards={case['wildcard_count']}), {case['matches']} matches: "
            f"before={case['before']['median_ms']:.3f} ms -> after={case['after']['median_ms']:.3f} ms "
            f"({case['speedup']:.1f}x) | python_re={re_ms:.3f} ms "
            f"(ntt_vs_re={case['ntt_vs_python_re_speedup']:.2f}x, winner={case['winner']})"
        )
    return (
        f"[{case['case_kind']}] {case['chars']} chars, m={case['pattern_len']} "
        f"(wildcards={case['wildcard_count']}), {case['matches']} matches: "
        f"ntt={case['local']['median_ms']:.3f} ms | python_re={re_ms:.3f} ms "
        f"(ntt_vs_re={case['ntt_vs_python_re_speedup']:.2f}x, winner={case['winner']})"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path)
    parser.add_argument("--after", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--local", action="store_true", help="Benchmark current checkout NTT vs python re")
    parser.add_argument("--copies", type=int, nargs="+", default=[1, 32])
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 15 or not all(1 <= n <= 64 for n in args.copies):
        parser.error("use 1..15 repeats and 1..64 copies per case")
    if args.worker:
        print(json.dumps(measure(args.worker, args.copies, args.repeats)))
        return
    if args.local:
        receipt = measure_local(args.copies, args.repeats)
        if args.output:
            if args.output.exists():
                parser.error("output already exists")
            with args.output.open("x", encoding="utf-8") as stream:
                json.dump(receipt, stream, indent=2, allow_nan=False)
                stream.write("\n")
        for case in (*receipt["cases"], *receipt["adversarial_cases"]):
            print(_format_case_line(case))
        return
    if not (args.before and args.after and args.output):
        parser.error("--before, --after and --output are required (or pass --local)")
    if args.output.exists():
        parser.error("output already exists")
    receipt = compare(args.before, args.after, args.copies, args.repeats)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, indent=2, allow_nan=False)
        stream.write("\n")
    for case in (*receipt["cases"], *receipt["adversarial_cases"]):
        print(_format_case_line(case))


if __name__ == "__main__":
    main()
