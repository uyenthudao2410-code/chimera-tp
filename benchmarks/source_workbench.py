"""Explore measured source versions locally. No daemon, remote host or repo writes."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .batch_dispatch import select_files


def manifests(roots, manifest=None):
    if manifest is not None:
        if roots:
            raise ValueError("Dùng danh sách dự án hoặc --manifest.")
        entries = json.loads(manifest.read_text(encoding="utf-8-sig"))
        if not isinstance(entries, list) or any(
            not isinstance(row, dict) or set(row) != {"repo", "paths"}
            or not isinstance(row["repo"], str) or not Path(row["repo"]).is_absolute()
            for row in entries
        ):
            raise ValueError("Mỗi mục cần repo tuyệt đối và paths.")
        result = [(Path(row["repo"]).resolve(strict=True), row["paths"]) for row in entries]
    else:
        resolved = [p.resolve(strict=True) for p in roots]
        if not 1 <= len(resolved) <= 8:
            raise ValueError("Chọn từ một đến tám thư mục.")
        result = [(p, select_files(p, 1024 * 1024)[0]) for p in resolved]
    if not 1 <= len(result) <= 8 or len({p for p, _ in result}) != len(result):
        raise ValueError("Cần từ một đến tám dự án khác nhau.")
    return result


def _index(value, size):
    i = int(value)
    if not 1 <= i <= size:
        raise ValueError(f"Chọn số từ 1 đến {size}.")
    return i - 1


class Workspace:
    def __init__(self, views, entries, literals):
        self.views = views
        self.entries = entries
        self.literals = literals
        self.tokens = {}

    def command(self, line):
        words = line.split()
        if not words:
            raise ValueError("Lệnh trống.")
        verb, *args = words
        items = list(range(len(self.entries)))
        selected = None
        if verb in ("files", "only", "update") and args:
            index = _index(args.pop(0), len(items))
            paths = self.entries[index][1]
            if verb == "files" and not args:
                return {"project": index + 1, "paths": paths}
            if not args or verb == "files":
                raise ValueError("Cần danh sách số thứ tự tệp.")
            items = [index]
            selected = [paths[_index(value, len(paths))] for value in args]
        elif verb not in ("live", "summary", "refresh", "first") or args:
            raise ValueError("Dùng live, summary, first, refresh, files N, only N I J hoặc update N I J.")

        requests = []
        for i in items:
            root, paths = self.entries[i]
            if verb == "live":
                spec = dict(action="live", paths=paths, literals=self.literals)
            else:
                action = {"update": "derive", "refresh": "refresh"}.get(verb, "pinned")
                if i not in self.tokens:
                    raise ValueError("Cần chạy live để tạo phiên bản.")
                spec = dict(action=action, snapshot_id=self.tokens[i])
                if verb == "update":
                    spec["update"] = selected
                elif verb == "only":
                    spec["select"] = selected
                elif verb == "first":
                    spec["select"] = paths[:3]
            requests.append(dict(repo=root, top=3, **spec))
        start = time.perf_counter_ns()
        results = self.views.query(requests)
        elapsed = time.perf_counter_ns() - start
        rows = []
        for i, row in zip(items, results, strict=True):
            if row["ok"]:
                self.tokens[i] = row["snapshot_id"]
            root = self.entries[i][0]
            rows.append(dict(project=i + 1, repo=str(root),
                             **{k: v for k, v in row.items() if k != "snapshot_id"}))
        return dict(command=verb, elapsed_ms=round(elapsed / 1e6, 3), results=rows)


def display(output, as_json):
    if as_json:
        print(json.dumps(output, ensure_ascii=True, separators=(",", ":")))
        return
    if "paths" in output:
        for i, path in enumerate(output["paths"], 1):
            print(f"{i:3}  {path!r}")
        return
    print(f"\n{output['command']}  ·  {output['elapsed_ms']:.3f} ms")
    for row in output["results"]:
        label = f"[{row['project']}] {Path(row['repo']).name!r}"
        if not row["ok"]:
            print(f"{label}  {row['error']}  ·  Chạy live để đọc lại danh sách.")
            continue
        s = row["summary"]
        source = {"snapshot": "bản lưu", "disk": "đã đọc từ đĩa", "delta": "cập nhật một phần"}[row["source"]]
        if row["derived"] and row["source"] == "snapshot":
            source += " cập nhật một phần"
        print(f"{label}  {source}  ·  {s['files']} tệp  ·  {s['bytes']:,} byte  ·  {s['lf']:,} LF"
              f"  ·  {s['symbols'] + s['python_parse_errors']} khai báo hoặc mẫu khớp"
              f"  ·  {s['python_parse_errors']} lỗi phân tích Python")
        print(f"    Kiểm tra {row['disk_checked']} tệp, phân tích {row['analyzed']} tệp"
              f"  ·  {row['snapshot_revision'][:12]}  ·  còn tối đa {row['expires_in_ms'] / 1000:.1f} s")
        if s["literal_counts"]:
            print(f"    Số lần khớp  {s['literal_counts']!r}")
        print("    Tệp đứng đầu  " + ", ".join(repr(item["file"]) for item in s["top"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="*", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--literal", action="append", default=[])
    parser.add_argument("--interactive", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        entries = manifests(args.roots, args.manifest)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    previous = os.environ.get("CHIMERA_BATCH_MODE")
    os.environ["CHIMERA_BATCH_MODE"] = "lab"
    from chimera_tp.platform.source_views import SourceViews
    from chimera_tp.platform.syntax_worker import shutdown

    try:
        if not args.json:
            if args.manifest:
                print("Đang dùng đúng danh sách trong tệp manifest.")
            else:
                print("Mẫu Git tối đa 64 tệp và 1 MiB mỗi dự án. Lệnh files N liệt kê danh sách.")
        with SourceViews() as views:
            workspace = Workspace(views, entries, args.literal)
            for command in (["live"] if args.interactive else ["live", "summary", "first", "refresh"]):
                result = workspace.command(command)
                display(result, args.json)
                if not all(r["ok"] for r in result["results"]):
                    return 1
            if args.interactive:
                if not args.json:
                    print("Lệnh  summary | first | files N | only N I J | update N I J | refresh | live | quit")
                for line in sys.stdin:
                    if line.strip() in ("quit", "exit"):
                        break
                    try:
                        display(workspace.command(line), args.json)
                    except ValueError as exc:
                        print(json.dumps({"error": str(exc)}) if args.json else str(exc))
        return 0
    finally:
        shutdown()
        if previous is None:
            os.environ.pop("CHIMERA_BATCH_MODE", None)
        else:
            os.environ["CHIMERA_BATCH_MODE"] = previous


if __name__ == "__main__":
    raise SystemExit(main())
