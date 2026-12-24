"""Verify bounded Nano summaries and exact source retrieval through loopback MCP.

Run from this checkout. Pass one or more source files, and --port for a
running local node. Without --port the daemon lives in a temporary directory.
Only measurements, source identifiers and digests are written to the evidence file.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import tempfile
import time


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


@contextmanager
def server(port, files):
    if port:
        yield port
        return
    from chimera_tp.dashboard import OpsConfig, ChimeraDaemon

    with tempfile.TemporaryDirectory(prefix="nano-loopback-") as folder:
        root = Path(folder)
        old = os.environ.get("CHIMERA_AKASHIC_DB")
        os.environ["CHIMERA_AKASHIC_DB"] = str(root / "akashic.sqlite3")
        cfg = OpsConfig(
            role="server", node_name="nano-verify", dashboard_bind="127.0.0.1:0",
            beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0,
            warp_port=-1, edge_proxy_port=-1, search_roots=[], edge_targets={},
            allowed_query_roots=sorted({str(p.parent) for p in files}), phantom_enabled=False,
        )
        daemon = ChimeraDaemon(config=cfg, ops_dir=root / "ops", auto_seed_on_empty=False)
        try:
            daemon.start()
            yield daemon.http_addr[1]
        finally:
            try:
                daemon.close()
            finally:
                if old is None:
                    os.environ.pop("CHIMERA_AKASHIC_DB", None)
                else:
                    os.environ["CHIMERA_AKASHIC_DB"] = old


def call(port, file, digest, **spec):
    op = {"op": "nano_projection", "path": file.name, "sha256": digest, **spec}
    args = {"repo": str(file.parent), "include_psychic_trailer": False, "ops": [op]}
    params = {"name": "chimera_xray_batch", "arguments": args}
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    start = time.monotonic()
    try:
        conn.request("POST", "/mcp", json.dumps(request).encode(), {"Content-Type": "application/json"})
        response = conn.getresponse()
        raw = response.read()
        elapsed = round((time.monotonic() - start) * 1000, 2)
        check(response.status == 200, f"HTTP {response.status}")
    finally:
        conn.close()
    result = json.loads(raw).get("result", {})
    obj = result.get("structuredContent", {})
    check(not result.get("isError") and obj.get("results"), "No structured result for " + file.name)
    row = obj["results"][0]
    check(row.get("ok") and row.get("sha256") == digest, "Stale or failed projection of " + file.name)
    check("content" in row, "Page spilled for " + file.name)
    size = len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode())
    return row, {"row_bytes": size, "rpc_bytes": len(raw), "ms": elapsed}


def measure(port, file, encoding=None):
    data = file.read_bytes()
    digest = sha256(data).hexdigest()
    source = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    summary, first = call(port, file, digest, detail="summary")
    check(summary["kind"] == "summary" and summary["complete"] and
          summary["next_offset"] is None and first["rpc_bytes"] <= 4500, "L0 budget: " + file.name)
    check(summary["shown"] + summary["omitted"] + summary["bindings_skipped"] == summary["records"],
          "Missing coverage information")
    check(not summary["warning_count"] and summary["shown"] > 0, "No complete index: " + file.name)
    warm, second = call(port, file, digest, detail="summary")
    check(warm["cache_hit"] and warm["content"] == summary["content"], "Inconsistent cache")
    check(second["rpc_bytes"] <= 4500, "Warm L0 budget: " + file.name)
    labels = [row.split(" ", 1) for row in summary["content"].split("\n")]
    check(len(labels) == summary["shown"], "Broken summary records")
    # Exercise discovery of a member inside a large container, if available.
    # Prefer qualified methods over a route or a module-wide HTML wrapper.
    names = []
    for location, name in labels:
        first_line, _, last_line = location.partition("-")
        start, end = int(first_line), int(last_line or first_line)
        if len(name) <= 80 and all(part.isidentifier() for part in name.split(".")):
            names.append((start, end, name))
    check(names, "No addressable symbol for " + file.name)
    line, last, label = min(names, key=lambda item: (
        item[1] - item[0] >= 40, "." not in item[2], abs(item[1] - item[0] - 12), item[0]))
    filtered, query = call(port, file, digest, detail="summary", query=label.swapcase())
    check(filtered["matched"] and label in filtered["content"], "Search failed for " + file.name)
    code, focus = call(port, file, digest, focus=int(line))
    check(code["kind"] == "source_lines", "Wrong focus kind")
    start, end = code["start_line"], code["end_line"]
    check(start == line and end == last, "Focus range does not match " + file.name)
    expected = "\n".join(source.split("\n")[start - 1:end])
    pieces = [code["content"]]
    focus_bytes = focus["rpc_bytes"]
    while code["next_offset"] is not None:
        position = code["next_offset"]
        check(len(pieces) <= 600 and position > code["offset"], "No progress")
        code, more = call(port, file, digest, focus=int(line), offset=position)
        focus_bytes += more["rpc_bytes"]
        pieces.append(code["content"])
    check("".join(pieces) == expected, "Source mismatch: " + file.name)
    report = {
        "file": file.name, "sha256": digest, "bytes": len(data),
        "summary_bytes": summary["view_bytes"], "summary_pages": 1,
        "records": summary["records"], "shown": summary["shown"], "omitted": summary["omitted"],
        "bindings_skipped": summary["bindings_skipped"], "first": first, "warm": second,
        "initial_cache_hit": summary["cache_hit"], "query": query, "focus": focus,
        "focus_symbol": label, "focus_lines": [start, end], "focus_pages": len(pieces), "source_match": True,
        "total_rpc_bytes": first["rpc_bytes"] + query["rpc_bytes"] + focus_bytes,
    }
    if encoding:
        report["source_tokens"] = len(encoding.encode_ordinary(source))
        report["summary_tokens"] = len(encoding.encode_ordinary(summary["content"]))
        report["query_tokens"] = len(encoding.encode_ordinary(filtered["content"]))
        report["focus_tokens"] = len(encoding.encode_ordinary(expected))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--tokens", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    files = [file.resolve(strict=True) for file in args.files]
    encoding = None
    if args.tokens:
        import tiktoken
        encoding = tiktoken.get_encoding("o200k_base")
    samples = []
    with server(args.port, files) as port:
        if not args.port:
            import psutil
            proc = psutil.Process()
            samples.append(proc.memory_info().rss)
        records = []
        for file in files:
            records.append(measure(port, file, encoding))
            if not args.port:
                samples.append(proc.memory_info().rss)
    report = {"transport": "http-loopback", "live": bool(args.port), "files": records}
    if encoding:
        report["encoding"] = encoding.name
    if samples:
        report["process_rss_mib"] = [round(n / 1048576, 2) for n in samples]
        peak = getattr(proc.memory_info(), "peak_wset", None)
        if peak:
            report["process_peak_mib"] = round(peak / 1048576, 2)
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2)
            stream.write("\n")
        print(json.dumps(dict(files=len(files), max_row_bytes=max(r["first"]["row_bytes"] for r in records),
                              max_rpc_bytes=max(r["first"]["rpc_bytes"] for r in records),
                              peak_mib=report.get("process_peak_mib"), matches=len(records))))
    else:
        print(json.dumps(report))


if __name__ == "__main__":
    main()
