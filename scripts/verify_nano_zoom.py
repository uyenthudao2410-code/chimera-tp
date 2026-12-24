"""Compare two Nano retrieval paths against the same file on a loopback node.

The reference uses summary, query and consecutive focus pages. The target
uses one zoom and, when necessary, a section from its map. Measure response
bytes until both paths have delivered the entire selected range. Neither the
source nor an estimate of billed tokens is written to the report.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path

from scripts.verify_nano_projection import call, check, server


def read_pages(fetch, first, options, lines, through=None):
    """Validate the page receipts independently, including split UTF-8 lines."""
    row, cost = first
    start, end = row["start_line"], row["end_line"]
    check(1 <= start <= end <= len(lines), "Invalid source range")
    body = "\n".join(lines[start - 1:end]).encode()
    check(body, "Empty source range")
    check(through is None or start <= through <= end, "Target outside reference")
    expected_end = len(body) if through is None else len("\n".join(lines[start - 1:through]).encode())
    position = rpc = pages = 0
    current_line = start
    prefix = None
    while True:
        check(row.get("kind") == "source_lines" and
              (row["start_line"], row["end_line"]) == (start, end), "Source range changed")
        chunk = row["content"].encode()
        stop = position + len(chunk)
        check(chunk and row["offset"] == position and row["view_bytes"] == len(body) and
              body[position:stop] == chunk, "Missing, repeated or incorrect page bytes")
        continuation = stop if stop < len(body) else None
        complete = position == 0 and continuation is None
        check(row["next_offset"] == continuation and row["complete"] is complete and
              row["truncated"] is not complete, "Inconsistent continuation")
        last = current_line + chunk.count(b"\n")
        if not complete:
            expected_receipt = {
                "start": current_line, "end": last,
                "left_cut": position > 0 and body[position - 1] != 10,
                "right_cut": continuation is not None and body[stop] != 10,
            }
            check(row.get("page") == expected_receipt, "Incorrect line receipt")
        rpc += cost["rpc_bytes"]
        pages += 1
        if prefix is None and stop >= expected_end:
            prefix = {"pages": pages, "rpc_bytes": rpc, "content_bytes": stop}
        if continuation is None:
            break
        check(pages < 5000, "Excessive page count")
        position, current_line = stop, last
        row, cost = fetch(**options, offset=position)
    return {
        "range": [start, end], "pages": pages, "content_bytes": len(body),
        "rpc_bytes": rpc, "through_target": prefix, "source_match": True,
    }


def measure(port, file, symbol, where=""):
    original = file.read_bytes()
    digest = sha256(original).hexdigest()
    lines = original.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").split("\n")

    def fetch(**spec):
        row, cost = call(port, file, digest, **spec)
        check(row.get("source_bytes") == len(original), "Unexpected source length")
        return row, cost

    summary, intro = fetch(detail="summary")
    search, lookup = fetch(detail="summary", query=symbol)
    check(summary["complete"] and search["complete"] and search.get("matched", 0), "Lookup failed")
    options = {"op": "nano_zoom", "query": symbol}
    row, cost = fetch(**options, **({"where": where} if where else {}))
    check(row.get("symbol") == symbol, "Expected one exact symbol")
    outer = (row["start_line"], row["end_line"])
    navigation = []
    if row["kind"] == "focus_outline":
        check(row["complete"] and row["shown"] and row["shown"] + row["omitted"] == row["landmarks"],
              "Empty or incomplete map")
        check(row["view_bytes"] == len(row["content"].encode()), "Incorrect map size")
        if where:
            check(row["landmarks"] == 1, "Choose a unique landmark for the comparison")
        location = row["content"].split(" ", 1)[0]
        options["section"] = int(location.split("-", 1)[0])
        navigation.append(cost["rpc_bytes"])
        row, cost = fetch(**options)
        check(row["start_line"] == options["section"] and row["end_line"] - row["start_line"] < 60,
              "Section did not start at landmark or exceeded 60 lines")
    else:
        check(not where and row["kind"] == "source_lines", "Missing landmark map")
    target = read_pages(fetch, (row, cost), options, lines)
    first, last = target["range"]
    check(outer[0] <= first <= last <= outer[1], "Section escaped original symbol")
    baseline = read_pages(fetch, fetch(focus=symbol), {"focus": symbol}, lines, last)
    check(tuple(baseline["range"]) == outer, "Zoom and focus selected different symbols")
    check(file.read_bytes() == original, "Source changed during measurement")
    prefix = baseline["through_target"]
    return {
        "file": file.name, "sha256": digest, "symbol": symbol, "where": where or None,
        "source_bytes": len(original), "reference_source": baseline, "selected_source": target,
        "reference_calls_to_target": 2 + prefix["pages"],
        "reference_rpc_to_target": intro["rpc_bytes"] + lookup["rpc_bytes"] + prefix["rpc_bytes"],
        "zoom_calls_to_target": len(navigation) + target["pages"],
        "zoom_rpc_to_target": sum(navigation) + target["rpc_bytes"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("symbol")
    parser.add_argument("--where", default="")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    file = args.file.resolve(strict=True)
    with server(args.port, [file]) as port:
        report = measure(port, file, args.symbol, args.where)
    report["live"] = bool(args.port)
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2)
            stream.write("\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
