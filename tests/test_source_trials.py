"""Check the measurement harness against a small independent audit fixture."""
from __future__ import annotations

import copy
import hashlib
import json

import pytest

from benchmarks.batch_dispatch import make_jobs
from benchmarks.source_audit import audit
from benchmarks.source_sequence import choices, compare, update_scan_inputs
from benchmarks.source_workbench import Workspace, manifests
from chimera_tp.platform.source_views import SourceViews


def checksum(data):
    return hashlib.sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()


def fixture(omissions=2):
    projects = [dict(name=f"p{i}", files=11, bytes=500) for i in range(4)]
    samples = []
    for index in range(-1, 5):
        order = ["v4", "v3"] if index in (1, 3) else ["v3", "v4"]
        rows, old, current = [], [], []
        for j in range(4):
            content = checksum([index, j])
            rows.append(checksum(["file", index, j]))
            shared = dict(content=content, output=checksum([content, j, 8, []]),
                          symbols=j, files=11 if index < 0 else 11 - omissions, lf=8, git=0)
            old.append(dict(**shared, hits=0, executed=2))
            current.append(dict(**shared, action="live" if index < 0 else "pinned",
                                source="disk" if index < 0 else "snapshot", revision=checksum([j]),
                                checked=11 if index < 0 else 0, analyzed=11 if index < 0 else 0, derived=False))
        samples.append(dict(index=index, changed=None, selection=rows, order=order,
                            v3=dict(ns=100_000_000, projects=old, pressure={}),
                            v4=dict(ns=2_000_000 if index == 1 else 1_000_000, projects=current, pressure={})))
    return dict(schema=2, pairs=5, mode="subset", projects=projects, transport="loopback_http_batch",
                rss_end_mib=43, process_peak_mib=75, sessions=5, v3_posts=24, v4_posts=6, tool_calls=48,
                scheduler=dict(submitted=52, finished=52, active=0, waiting=0),
                initial=samples[0], trials=samples[1:])


def test_paired_statistics_include_cold_cost_and_real_outliers():
    data = fixture()
    result = audit(data)
    assert result["paired_median_x"] == 100 and result["at_least_100x"] == 4
    assert result["v4"]["p95_ms"] == 2 and result["v4"]["including_initial_ms"] == 7
    assert result["including_initial_x"] == 85.71 and result["matched"] == 20
    data["summary"] = result
    assert audit(data) == result


@pytest.mark.parametrize(("path", "forged"), [
    ("summary.paired_median_x", 200),
    ("scheduler.waiting", 1), ("scheduler.submitted", 57),
    ("scheduler.rejected", 1), ("sessions", 2), ("tool_calls", 47),
    ("v3_posts", 1), ("v4_posts", 30), ("process_peak_mib", 80),
    ("initial.v4.projects.0.source", "snapshot"),
    ("initial.v3.projects.0.files", 0),
    ("trials.1.order", ["v3", "v4"]), ("trials.2.changed", 1),
    ("trials.0.v4.ns", 0), ("trials.0.v4.pressure", {"commit_pct": 111}),
    ("trials.0.v4.projects.0.analyzed", 1), ("trials.0.v4.projects.2.checked", 4),
    ("trials.0.v4.projects.0.revision", "f" * 64),
    ("trials.2.v4.projects.0.action", "refresh"), ("trials.0.v3.projects.0.hits", 2),
    ("trials.2.v4.projects.2.output", "e" * 64),
    ("trials.2.v4.projects.2.content", "e" * 64),
    ("trials.2.v3.projects.3.lf", 7),
    ("trials.0.v4.projects.1.derived", True), ("trials.0.selection.1", "invalid"),
])
def test_reject_forged_report(path, forged):
    data = fixture()
    data["summary"] = audit(data)
    fields = [int(x) if x.isdecimal() else x for x in path.split(".")]
    target = data
    for field in fields[:-1]:
        target = target[field]
    target[fields[-1]] = forged
    with pytest.raises(ValueError):
        audit(data)


def test_two_independent_lifetimes():
    fixture_data = fixture(omissions=3)
    arms = []
    for label, sessions, scheduled in [("v3", 4, 48), ("v4", 1, 4)]:
        seq = dict(variant=label, projects=fixture_data["projects"], sessions=sessions, posts=sessions * 6,
                   platform="win32", python="3.11", rss_end_mib=35, process_peak_mib=78,
                   wall_ns=800_000_000 if label == "v3" else 500_000_000,
                   scheduler=dict(submitted=scheduled, finished=scheduled, active=0, waiting=0),
                   queries=5, rows=[])
        plan = choices(11, 5)
        for row in [fixture_data["initial"], *fixture_data["trials"]]:
            seq["rows"].append(dict(index=row["index"], selection=row["selection"],
                                    excluded=[] if row["index"] == -1 else [list(next(plan))] * 4, **row[label]))
        arms.append(seq)
    assert compare(*arms)["wall_x"] == 1.6
    assert compare(*arms[::-1])["matched_including_initial"] == 24
    for key in ("selection", "excluded"):
        corrupt = copy.deepcopy(arms[1])
        corrupt["rows"][3][key] = corrupt["rows"][2][key]
        with pytest.raises(ValueError):
            compare(arms[0], corrupt)
    assert len(set(choices(15, 400))) == 400


def test_reused_commands_match_fresh_v3_jobs_without_executable_lookups(monkeypatch):
    from types import SimpleNamespace

    def build(names):
        items = make_jobs(names, "mixed", reuse=True, native_git=True)
        return [items[0], dict(items[4], after=[], env={"OUT_repo": "true"})]

    original = ["a.py", "b.ts", "third.js", "last.js"]
    project = SimpleNamespace(jobs=build(original), selection=original[1:])
    expected = build(project.selection)
    monkeypatch.setattr("shutil.which", lambda *_: pytest.fail("repeated executable lookup"))
    update_scan_inputs(project)
    assert project.jobs == expected
    assert project.jobs[0]["complete_inputs"] == json.loads(project.jobs[0]["stdin_text"])


def test_cumulative_speed_tracks_the_entire_sequence():
    data = fixture(omissions=3)
    arms = []
    for variant in ("v3", "v4"):
        before = variant == "v3"
        n = 4 if before else 1
        count = 48 if before else 4
        arm = dict(variant=variant, setup="reuse_command", projects=data["projects"],
                   sessions=n, posts=n * 6, platform="win32", python="3.11",
                   rss_end_mib=35, process_peak_mib=78, queries=5,
                   scheduler=dict(submitted=count, finished=count, active=0, waiting=0), rows=[])
        plan = choices(11, 5)
        elapsed = 120_000_000 if before else 0
        for row in [data["initial"], *data["trials"]]:
            elapsed += row[variant]["ns"]
            arm["rows"].append(dict(index=row["index"], elapsed_ns=elapsed, selection=row["selection"],
                                    excluded=[] if row["index"] == -1 else [list(next(plan))] * 4, **row[variant]))
        arm["wall_ns"] = elapsed + 1
        arms.append(arm)
    assert compare(*arms)["sustained_100x"] == 0
    arms[0]["rows"][2]["elapsed_ns"] = 1
    with pytest.raises(ValueError, match="timestamps"):
        compare(*arms)


def test_manifest_changes_and_cli_bounds(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIMERA_BATCH_MODE", "lab")
    path = tmp_path / "a.ts"
    path.write_bytes(b"const one = 1\n")
    config = tmp_path / "inputs.json"
    config.write_text(json.dumps([dict(repo=str(tmp_path), paths=["a.ts"])]), encoding="utf-8")
    with SourceViews() as views:
        project = Workspace(views, manifests([], config), ["one", "two"])
        for command in ("", "only 1 1", "files 2", "update 1 0", "update 1", "refresh now", "bad"):
            with pytest.raises(ValueError):
                project.command(command)
        assert project.command("live")["results"][0]["summary"]["literal_counts"]["one"] == 1
        assert project.command("files 1")["paths"] == ["a.ts"]
        path.write_bytes(b"const two = 2\n")
        assert project.command("only 1 1")["results"][0]["summary"]["literal_counts"]["two"] == 0
        assert project.command("update 1 1")["results"][0]["summary"]["literal_counts"]["two"] == 1
        assert project.command("summary")["results"][0]["derived"]
        assert not project.command("refresh")["results"][0]["derived"]
    with pytest.raises(ValueError):
        manifests([tmp_path], config)
    config.write_text('[{"repo":"relative","paths":["a.ts"]}]')
    with pytest.raises(ValueError):
        manifests([], config)
