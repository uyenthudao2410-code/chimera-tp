"""Compare cached dispatch v3 with source_facts. Never edit a selected project.

Source-only cases compare the same two v3 outputs. The Git case additionally
runs and compares all three dynamic Git commands. Edit cases use temporary copies.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .batch_dispatch import git, make_jobs, select_files

MODES = ("pinned", "refresh", "edit", "verified_edit", "git", "subset", "mini")
CID = "benchmark-source-facts"


def checksum(obj) -> str:
    return hashlib.sha256(json.dumps(obj, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


class Project:
    def __init__(self, original, stage, mode):
        self.paths, size = select_files(original, 1024 * 1024)
        self.info = dict(name=original.name, files=len(self.paths), bytes=size)
        self.include_git = mode == "git"
        self.mode = mode
        self.token = ""
        inside = subprocess.check_output(git("rev-parse", "--is-inside-work-tree"),
                                         cwd=original, timeout=10).decode().strip()
        require(inside == "true", "expected Git workspace")
        self.root = original
        if stage is not None:
            self.root = stage.resolve()
            self.root.mkdir()
            for name in self.paths:
                src = original / name
                require(src.resolve(strict=True) == src and src.is_file(), "unsafe source")
                target = self.root / name
                require(target.resolve().is_relative_to(self.root), "invalid path")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, target)
            sizes = sorted(((self.root / name).stat().st_size, name) for name in self.paths
                           if (self.root / name).stat().st_size < 261800)
            _, self.target = sizes[len(sizes) // 2]
            self.original = (self.root / self.target).read_bytes()
            self.info["edit_fixture"] = {
                "suffix": Path(self.target).suffix, "bytes": len(self.original),
            }
        jobs = make_jobs(self.paths, "mixed", reuse=True, native_git=True)
        self.git_jobs = jobs[1:4]
        # Keep both v3 scan bodies intact and cacheable. Without timed Git
        # probes, supply the measured work-tree flag to the LF counter.
        self.jobs = jobs if self.include_git else [
            jobs[0], dict(jobs[4], after=[], env={"OUT_repo": inside}),
        ]
        self.common = dict(repo=str(self.root), conversation_id=CID)
        self.inside = inside
        self.selection = self.paths

    def select(self, index):
        # Ask a different follow-up question about the same source snapshot.
        # Each query excludes a pair of paths and preserves all other order.
        length = len(self.paths)
        if length < 4:
            raise ValueError("subset mode needs four or more files per project")
        i = index % length
        j = (i + 1 + index // length) % length
        if self.mode == "mini":
            selected = {i, (i + 1) % length, (j + 1) % length}
            require(len(selected) == 3, "need more files for three-file follow-ups")
            self.selection = [p for k, p in enumerate(self.paths) if k in selected]
        else:
            self.selection = [p for k, p in enumerate(self.paths) if k not in (i, j)]
        jobs = make_jobs(self.selection, "mixed", reuse=True, native_git=True)
        self.jobs = [jobs[0], dict(jobs[4], after=[], env={"OUT_repo": self.inside})]

    def edit(self, round_index):
        require(hasattr(self, "original"), "only edit scratch copies")
        path = self.root / self.target
        python = path.suffix.lower() == ".py"
        extra = (f"\n\ndef measured_change_{round_index}():\n    return {round_index}\n" if python
                 else f"\nfunction measured_change_{round_index}() {{ return {round_index} }}\n")
        require(path.resolve(strict=True) == path and path.is_relative_to(self.root), "invalid scratch path")
        path.write_bytes(self.original + extra.encode("ascii"))

    def run_jobs(self, endpoint, jobs):
        result = endpoint("chimera_commit_verify", {**self.common, "jobs": jobs, "use_cache": True})
        require(result.get("ok") and len(result.get("results", [])) == len(jobs),
                f"invalid v3 batch {result.get('error')}")
        rows = {r["id"]: r for r in result["results"]}
        require(all(r.get("ok") and r.get("rc") == 0 and not r.get("skipped") for r in rows.values()),
                "nonzero exit or skip")
        return rows

    @staticmethod
    def git_results(rows):
        return [(k, rows[k]["rc"], rows[k]["preview"]) for k in ("repo", "format", "docs") if k in rows]

    def baseline(self, endpoint):
        rows = self.run_jobs(endpoint, self.jobs)
        digest, symbols = rows["symbols"]["preview"].strip().split()
        line_digest, lines = rows["lines"]["preview"].strip().split()
        require(digest == line_digest, "source changed between baseline scans")
        values = (digest, int(symbols), int(lines), self.git_results(rows))
        return dict(output=checksum(values), content=digest, symbols=int(symbols), lf=int(lines),
                    files=len(self.selection), hits=sum(r.get("reuse") == "hit" for r in rows.values()),
                    git=len(values[-1]), executed=sum(r.get("reuse") == "executed" for r in rows.values()))

    def request(self, edited, initial):
        if initial:
            spec = dict(action="live", paths=self.paths)
        elif self.mode in ("refresh", "verified_edit"):
            spec = dict(action="refresh", snapshot_id=self.token)
        elif edited:
            spec = dict(action="derive", snapshot_id=self.token, update=[self.target])
        else:
            spec = dict(action="pinned", snapshot_id=self.token)
        if not initial and self.mode in ("subset", "mini"):
            spec["select"] = self.selection
        return spec

    def current(self, endpoint, edited, initial):
        spec = self.request(edited, initial)
        git_rows = self.run_jobs(endpoint, self.git_jobs) if self.include_git else {}
        if self.include_git:
            require(git_rows["repo"]["preview"].strip() == "true", "unexpected work-tree state")
        response = endpoint("chimera_xray_batch", {
            **self.common, "ops": [dict(op="source_facts", **spec)],
        })
        require(response.get("ok") and len(response.get("results", [])) == 1, "invalid X-Ray response")
        return self.accept(response["results"][0], git_rows)

    def accept(self, row, git_rows):
        require(row.get("ok"), str(row.get("error")))
        self.token = row["snapshot_id"]
        summary = row["summary"]
        require(summary["files"] == len(self.selection), "missing file")
        values = (summary["content_sha256"], summary["symbols"], summary["lf"], self.git_results(git_rows))
        return dict(output=checksum(values), content=values[0], symbols=values[1], lf=values[2],
                    files=summary["files"], revision=row["snapshot_revision"],
                    action=row["action"], git=len(values[-1]),
                    checked=row["disk_checked"], analyzed=row["analyzed"],
                    derived=row["derived"], source=row["source"])


def trial(pool, endpoint, projects, variant, edited, initial, views=None):
    def run(i):
        item = projects[i]
        if variant == "v3":
            return item.baseline(endpoint)
        return item.current(endpoint, edited == i, initial)

    start = time.perf_counter_ns()
    if views is not None and variant == "v4":
        require(not any(p.include_git for p in projects), "Git needs its separate dynamic probes")
        requests = [dict(repo=str(p.root), **p.request(edited == i, initial)) for i, p in enumerate(projects)]
        rows = views.query(requests)
        results = [p.accept(row, {}) for p, row in zip(projects, rows, strict=True)]
    else:
        results = list(pool.map(run, range(len(projects))))
    elapsed = time.perf_counter_ns() - start
    return {"ns": elapsed, "projects": results}


def compare(projects, pairs, mode, endpoint, views=None):
    from chimera_tp.platform.batch_scheduler import shared_scheduler

    report = dict(schema=2, mode=mode, projects=[p.info for p in projects], pairs=pairs,
                  python=sys.version.split()[0], trials=[], start_utc=time.strftime("%FT%TZ", time.gmtime()))
    scheduler = shared_scheduler()
    with ThreadPoolExecutor(len(projects)) as pool:
        list(pool.map(lambda _: time.sleep(0.005), projects))
        for index in range(-1, pairs):
            changed = None
            if index >= 0 and mode in ("subset", "mini"):
                for item in projects:
                    item.select(index)
            if index >= 0 and mode in ("edit", "verified_edit"):
                changed = index % len(projects)
                projects[changed].edit(index)
            order = ["v3", "v4"] if index % 2 == 0 else ["v4", "v3"]
            if index < 0:
                order = ["v3", "v4"]
            pair = dict(index=index, order=order, changed=changed)
            if mode in ("subset", "mini"):
                pair["selection"] = [checksum(item.selection) for item in projects]
            for variant in order:
                pressure = scheduler.stats()["sample"]
                pair[variant] = trial(pool, endpoint, projects, variant, changed, index < 0, views)
                pair[variant]["pressure"] = pressure
            for a, b in zip(pair["v3"]["projects"], pair["v4"]["projects"], strict=True):
                require(a["output"] == b["output"], f"mismatch at pair {index}")
            if index == -1:
                report["initial"] = pair
            else:
                report["trials"].append(pair)
    report["end_utc"] = time.strftime("%FT%TZ", time.gmtime())
    report["scheduler"] = scheduler.stats()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", type=Path, nargs="+")
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--pairs", type=int, default=30)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    roots = [p.resolve(strict=True) for p in args.roots]
    if (len(roots) not in (4, 5) or len(set(roots)) != len(roots)
            or len(set(p.name for p in roots)) != len(roots) or not 5 <= args.pairs <= 100):
        parser.error("choose four or five distinct projects and 5 to 100 pairs")
    if args.out and args.out.exists():
        parser.error("choose a new report file")
    os.environ["CHIMERA_BATCH_MODE"] = "lab"
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer
    from chimera_tp.platform.syntax_worker import shutdown
    from .source_audit import audit

    server = StreamableMcpServer()
    try:
        with tempfile.TemporaryDirectory(prefix="chimera-source-trial-") as temporary:
            edit = args.mode in ("edit", "verified_edit")
            projects = [Project(p, Path(temporary) / str(i) if edit else None, args.mode)
                        for i, p in enumerate(roots)]
            report = compare(projects, args.pairs, args.mode, server.call_tool)
            report["transport"] = "mcp_dispatch"
            report["summary"] = audit(report)
            print(json.dumps(report["summary"]))
            if args.out:
                with args.out.open("x", encoding="utf-8") as stream:
                    json.dump(report, stream, indent=2)
                    stream.write("\n")
    finally:
        shutdown()


if __name__ == "__main__":
    main()
