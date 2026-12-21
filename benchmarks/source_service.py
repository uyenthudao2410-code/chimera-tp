"""Mở một phiên đọc mã qua dịch vụ Chimera trên máy này."""
from __future__ import annotations

import argparse
import json
import sys
from http.client import HTTPException
from pathlib import Path

from chimera_tp.platform.source_views import SourceViewError, SourceViews

from .source_workbench import Workspace, display, manifests


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="*", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--port", type=int, default=9780)
    parser.add_argument("--literal", action="append", default=[])
    parser.add_argument("--interactive", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("Cổng phải nằm trong khoảng 1–65535.")
    try:
        entries = manifests(args.roots, args.manifest)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    anchor = f"http://127.0.0.1:{args.port}"
    if not args.json:
        print(f"Chimera MCP  {anchor}  ·  {len(entries)} dự án")
        if not args.manifest:
            print("Mẫu Git tối đa 64 tệp và 1 MiB mỗi dự án.")
    try:
        with SourceViews(anchor) as views:
            workspace = Workspace(views, entries, args.literal)
            for command in (["live"] if args.interactive else ["live", "summary", "refresh"]):
                output = workspace.command(command)
                display(output, args.json)
                if not all(row["ok"] for row in output["results"]):
                    return 1
            if args.interactive:
                if not args.json:
                    print("Lệnh  summary | first | files N | only N I J | update N I J | refresh | live | quit")
                for line in sys.stdin:
                    if line.strip() in ("quit", "exit"):
                        break
                    try:
                        display(workspace.command(line), args.json)
                    except (json.JSONDecodeError, UnicodeError):
                        raise
                    except ValueError as exc:
                        print(json.dumps({"error": str(exc)}) if args.json else str(exc))
    except (OSError, HTTPException, SourceViewError, ValueError) as exc:
        message = f"Lỗi khi truy vấn {anchor}  {exc}"
        print(json.dumps({"error": message}) if args.json else message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    # Redirected Windows streams can default to a legacy code page even when
    # the console is Unicode. Only configure streams for the standalone CLI.
    from chimera_tp.daemon_entry import _configure_utf8

    _configure_utf8()
    raise SystemExit(main())
