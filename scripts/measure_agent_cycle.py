"""Reproducible v44/candidate comparisons. Always use private fixture repositories.

Windows: python -B scripts/measure_agent_cycle.py OLD NEW --pairs 5
Linux receiver: run one --probe at a time via peer_guard.limited_command.
For a release, point OLD and NEW at immutable release roots.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def elapsed(t):
    return round((time.perf_counter() - t) * 1000, 3)


def fixture(root):
    for directory in ("pkg", "tests"):
        (root / directory).mkdir()
        (root / directory / "__init__.py").touch()
    (root / "pkg/core.py").write_text("def calc(x):\n    return x-1\n")
    (root / "pkg/api.py").write_text("from .core import calc\n")
    test = ("import unittest\nfrom pkg.api import calc\nclass Calc(unittest.TestCase):\n"
            "    def test_calc(self): self.assertEqual(calc(2), 3)\n")
    (root / "tests/test_z.py").write_text(test)
    for i in range(7):
        (root / f"tests/test_a{i}.py").write_text(
            "import unittest\nclass Basic(unittest.TestCase):\n"
            "    def test_basic(self): self.assertTrue(True)\n")
    (root / "check.py").write_text(
        "import os,sys\nsys.exit(0 if os.getenv('CHIMERA_LOCAL_FIXTURE_MODE')=='ok' else 1)\n")
    (root / "nested/a/b/c/d").mkdir(parents=True)
    (root / "nested/a/b/c/d/version").write_text("a")
    (root / "batch.py").write_text(
        "import os,pathlib\nprint(os.getenv('CHIMERA_LOCAL_FIXTURE_MODE'),"
        "pathlib.Path('nested/a/b/c/d/version').read_text())\n")


def transitions(mcp, root):
    observed, hits, times = [], [], []
    cmd = [sys.executable, "-I", "-B", "-S", "check.py"]
    for value, force in (("ok", False), ("ok", False), ("bad", False),
                         ("bad", True), ("ok", False), ("ok", True)):
        os.environ["CHIMERA_LOCAL_FIXTURE_MODE"] = value
        start = time.perf_counter()
        r = mcp.call_tool("chimera_commit_verify", dict(
            repo=str(root), changed_files=["check.py"], cmd=cmd, auto_harvest=False,
            force=force, offload="local", cacheable=True))
        times.append(elapsed(start))
        hits.append(r["cache_hit"])
        observed.append(r["ok"])
    batch_ok = []
    for value, data in (("ok", "a"), ("bad", "a"), ("bad", "b")):
        os.environ["CHIMERA_LOCAL_FIXTURE_MODE"] = value
        if data == "b":
            (root / "nested/a/b/c/d/version").write_text(data)
        r = mcp.call_tool("chimera_commit_verify", dict(repo=str(root), jobs=[
            dict(id="batch", argv=cmd[:-1] + ["batch.py"], cacheable=True)
        ]))
        batch_ok.append(r["ok"] and f"{value} {data}" in r["summary"])
    expected = [True, True, False, False, True, True]
    return dict(correct=sum(x == y for x, y in zip(observed, expected)), states=observed,
                hits=hits, hot_ms=times[1], refresh_ms=times[-1], dag_correct=sum(batch_ok))


def workflow(mcp, root, upgraded):
    previous, calls, sent, bytes_out = "", 0, 0, 0
    times, states, truth = [], [], []
    files = ["pkg/core.py", "tests/test_z.py", "pkg/api.py"]
    for phase in range(3):
        if phase == 1:
            (root / files[0]).write_text("def calc(x):\n    return x+1\n")
        # Independent reference, never reusing a Python bytecode cache.
        actual = subprocess.run(
            [sys.executable, "-B", "-S", "-X", "pycache_prefix=.independent", "-m",
             "unittest", "tests.test_z"], cwd=root, capture_output=True, timeout=15,
        )
        assert actual.returncode in (0, 1) and b"Ran 1 test" in actual.stderr, actual.stderr
        truth.append(actual.returncode == 0)
        start = time.perf_counter()
        if upgraded:
            res = mcp.call_tool("chimera_hive_cortex", dict(
                repo=str(root), action="agent_cycle", goal="verify", conversation_id="ab",
                previous=previous, changed_files=files[:1]))
            previous = res["context_id"]
            calls += 1
            sent += len(res["context"])
            assert res["plan"]["tests"] == ["tests/test_z.py"], res["plan"]
        else:
            read = mcp.call_tool("chimera_xray_batch", dict(
                repo=str(root), bypass_cache=True,
                ops=[dict(op="file_slice", path=p, start_line=1, end_line=12) for p in files]))
            sent += sum(bool(row.get("content")) for row in read["results"])
            bytes_out += len(json.dumps(read).encode())
            res = mcp.call_tool("chimera_commit_verify", dict(
                repo=str(root), offload="local", auto_harvest=False, changed_files=files[:1]))
            calls += 2
        times.append(elapsed(start))
        bytes_out += len(json.dumps(res).encode())
        states.append(res["ok"])
    assert truth == [False, True, True]
    return dict(correct=sum(x == y for x, y in zip(states, truth)), states=states,
                calls=calls, snippets=sent, wire_bytes=bytes_out, repeat_ms=times[-1],
                fresh_ms=times[0], edit_ms=times[1], turn_sum_ms=round(sum(times), 3))


def operation(mcp, reference, case):
    from chimera_tp.omega_spine.contract_gate import check_python_contracts
    from chimera_tp.omega_spine.precog_tournament import syntax_gate_content

    rel = "chimera_tp/omega_spine/streamable_mcp.py"
    src = (reference / rel).read_text(encoding="utf-8")
    if case == "burst":
        # Eight distinct edits, including an invalid return at module scope.
        # Do not reuse result objects even when the interpreter stays alive.
        times, outcomes, pids, peaks, cpu_ms = [], [], set(), [], []
        for i in range(8):
            text = src + ("\nreturn 17\n" if i in (2, 6) else f"\nnumber = {i}\n")
            start = time.perf_counter()
            result = syntax_gate_content(text, rel)
            times.append(elapsed(start))
            outcomes.append(result["ok"])
            worker = result["worker"]
            if worker.get("pid"):
                pids.add(worker["pid"])
            peaks.append(worker["peak_rss_mib"])
            cpu_ms.append(worker["cpu_ms"])
        assert outcomes == [True, True, False, True, True, True, False, True], outcomes
        return dict(ok=True, correct=len(outcomes), cold_ms=times[0], warm_ms=statistics.median(times[1:]),
                    times_ms=times, workers=len(pids) if pids else None,
                    worker_peak=max(peaks), worker_cpu_ms=sum(cpu_ms),
                    input_sha256=hashlib.sha256(src.encode()).hexdigest())
    if case == "contract":
        result = check_python_contracts(reference, {rel: src})
    elif case == "syntax":
        result = syntax_gate_content(src, rel)
    elif case == "surgical":
        for name in ("_tool_commit_verify", "_tool_atomic_patch", "_tool_xray_batch",
                     "syntax_gate_content", "check_python_contracts"):
            result = mcp.call_tool("chimera_surgical_bundle", dict(
                repo=str(reference), symbol=name, hops=2))
            assert result.get("definitions"), name
    else:
        result = mcp.call_tool("chimera_atomic_patch", dict(
            repo=str(reference), dry_run=True, contract_gate="strict",
            edits=[dict(path=rel, old="def _tool_commit_verify(", new="def _tool_commit_verify(")]))
    diags = result.get("diagnostics") or result.get("contract_diagnostics") or []
    worker = result.get("worker") or {}
    return dict(ok=result["ok"], diagnostics=[d["code"] for d in diags],
                input_sha256=hashlib.sha256(src.encode()).hexdigest(),
                worker_peak=worker.get("peak_rss_mib"), worker_cpu_ms=worker.get("cpu_ms"),
                worker_work_ms=worker.get("work_ms"))


def probe(root, reference, case):
    sys.path.insert(0, str(root))
    from chimera_tp import __file__ as package_file
    from chimera_tp.omega_spine.hook_router import OmegaSpineRuntime
    from chimera_tp.platform.zygote_worker import current_peak_rss_mib, current_private_mib, current_rss_mib

    assert Path(package_file).resolve().parents[1] == root
    upgraded = (root / "chimera_tp/omega_spine/agent_cycle.py").is_file()
    if sys.platform.startswith("linux"):
        from chimera_tp.platform import peer_guard
        admission = peer_guard.reserve(peer_guard.DEFAULT_ROOT)
    else:
        admission = contextlib.nullcontext()
    with admission as ticket, tempfile.TemporaryDirectory(prefix="chimera-agent-ab-") as td:
        tmp = Path(td)
        work = tmp / "work"
        work.mkdir()
        fixture(work)
        t0 = time.perf_counter()
        rt = OmegaSpineRuntime(ops_dir=tmp / "ops", ephemeral=True, enable_dotnet_build=False)
        try:
            row = dict(case=case, runtime=root.name, startup_ms=elapsed(t0),
                       before_mib=current_rss_mib(), initial_peak_mib=current_peak_rss_mib())
            t1 = time.perf_counter()
            cpu = time.process_time()
            if case == "verify":
                row.update(transitions(rt.mcp, work))
            elif case == "workflow":
                row.update(workflow(rt.mcp, work, upgraded))
            else:
                row.update(operation(rt.mcp, reference, case))
            row.update(ms=elapsed(t1), cpu_ms=round((time.process_time() - cpu) * 1000, 2),
                       peak_mib=current_peak_rss_mib(), end_mib=current_rss_mib(),
                       private_mib=current_private_mib())
        finally:
            rt.close()
        if ticket:
            assert ticket["limits_verified"]
            health = peer_guard.recheck_running(peer_guard.DEFAULT_ROOT, ticket["effective_policy"])
            row["peer"] = {k: health[k] for k in ("temp_c", "load1", "service_p95_ms", "available_ram_mib")}
    return row


def measured_process(runtime, reference, case):
    import psutil
    cmd = [sys.executable, "-I", "-B", "-S", str(Path(__file__).resolve()),
           str(reference), str(runtime), "--probe", case]
    started = time.perf_counter()
    peak_tree = peak_children = 0
    seen_cpu = {}
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        parent = psutil.Process(proc.pid)
        while proc.poll() is None:
            try:
                rss = parent.memory_info().rss
                children = 0
                for p in parent.children(recursive=True):
                    with p.oneshot():
                        children += p.memory_info().rss
                        times = p.cpu_times()
                        seen_cpu[p.pid] = times.user + times.system
                peak_children = max(peak_children, children)
                peak_tree = max(peak_tree, rss + children)
            except psutil.Error:
                pass
            if time.perf_counter() - started > 100:
                proc.kill()
                raise TimeoutError(case)
            time.sleep(0.005)
        out, err = proc.communicate()
        if proc.returncode:
            raise RuntimeError(err[-1500:].decode(errors="replace"))
    result = json.loads(out.splitlines()[-1])
    result.update(process_ms=elapsed(started), tree_mib=round(peak_tree / 1048576, 2),
                  children_mib=round(peak_children / 1048576, 2),
                  child_cpu_sample_ms=round(sum(seen_cpu.values()) * 1000, 2))
    return result


def summary(rows):
    result = {}
    for key in rows[0]:
        sample = sorted(r[key] for r in rows if type(r.get(key)) in (int, float))
        if sample:
            result[key] = [round(statistics.median(sample), 3),
                           sample[math.ceil(len(sample) * 0.95) - 1], max(sample)]
    return result


def main():
    cases = ["verify", "workflow", "syntax", "contract", "patch", "surgical", "burst"]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--probe", choices=cases)
    parser.add_argument("--cases", nargs="+", choices=cases, default=cases)
    parser.add_argument("--pairs", type=int, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    old, new = args.reference.resolve(), args.candidate.resolve()
    if args.probe:
        print(json.dumps(probe(new, old, args.probe)))
        return
    if sys.platform.startswith("linux"):
        parser.error("use --probe inside the receiver's limited_command")
    rows = []
    for case in args.cases:
        for i in range(args.pairs):
            for path in ((old, new) if i % 2 == 0 else (new, old)):
                row = measured_process(path, old, case)
                rows.append(row)
        for path in (old, new):
            series = [r for r in rows if r["case"] == case and r["runtime"] == path.name]
            print(case, path.name, json.dumps(summary(series)), flush=True)
    if args.output:
        with args.output.open("x", encoding="utf-8") as handle:
            json.dump(rows, handle, indent=2)


if __name__ == "__main__":
    main()
