"""Challenge X-Ray with in-place edits, atomic saves and temporary external hard links."""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import math
import os
import re
import statistics
import sys
import tempfile
import time
from pathlib import Path

EDITS = 500
ALIASES = 20
SITES = ("symbol", "slice", "outline", "regex", "sha256")
INTERNAL = ("fingerprint", "snapshot", "standalone", "historical")


def source(value):
    return f"def tag_{value:04d}(): pass\ndef proof():\n    return {value:04d} + 0\n".encode()


def marker(text, prefix="return "):
    match = re.search(prefix + r"([0-9]{4})", text)
    if not match:
        raise ValueError(f"missing {prefix!r} witness")
    return int(match[1])


def summary(data, epoch, *, live, reference=False):
    if data["epoch"] != epoch or data["live"] is not live or data["pid"] <= 0:
        raise ValueError("wrong X-Ray process")
    rows = data["rows"]
    if len(rows) != EDITS + ALIASES or data["files"] != 150 or data["bytes"] != len(source(1000)):
        raise ValueError("incomplete edit sequence")
    if type(data["mtime_ns"]) is not int or data["mtime_ns"] <= 0:
        raise ValueError("missing original timestamp")
    faults = dict.fromkeys(SITES + (() if live else INTERNAL), 0)
    seen = set()
    times = []
    for n, row in enumerate(rows, 1):
        value = n + 1000
        kind = "alias" if n > EDITS else ("inplace" if n % 2 else "replace")
        if row["method"] != kind or row["mtime_ns"] != data["mtime_ns"] or row["i"] != n:
            raise ValueError("invalid edit or timestamp")
        digest = hashlib.sha256(source(value)).hexdigest()
        if row["written"] != digest or not 0 < row["ms"] < math.inf:
            raise ValueError("unconfirmed edit")
        for key in SITES:
            faults[key] += int(row[key] != (digest if key == "sha256" else value))
        if not live:
            key = row["fingerprint"]
            if not re.fullmatch(r"[0-9a-f]{32}(?:[0-9a-f]{32})?", key):
                raise ValueError("invalid content fingerprint")
            faults["fingerprint"] += int(key in seen)
            seen.add(key)
            faults["snapshot"] += int(row["snapshot"] != value)
            faults["standalone"] += int(row["standalone"] != value)
            faults["historical"] += int(row["historical"] != 1000)
        times.append(row["ms"])
    if not reference and any(faults.values()):
        raise ValueError(f"stale X-Ray observation {faults}")
    if not live:
        first, last = data["handles"]
        if first <= 0 or last <= 0 or last > first + 6:
            raise ValueError("unreleased process handles")
    result = dict(errors=faults, transactions=len(rows), median=statistics.median(times),
                  p95=sorted(times)[math.ceil(.95 * len(times)) - 1], maximum=max(times))
    if "summary" in data and data["summary"] != result:
        raise ValueError("incorrect X-Ray mutation summary")
    return result


class Live:
    def __init__(self, epoch):
        self.http = http.client.HTTPConnection("127.0.0.1", 9780, timeout=15)
        self.epoch = epoch
        self.counter = 0
        self.pid = self.identity()

    def identity(self):
        self.http.request("GET", "/.well-known/chimera.json")
        response = self.http.getresponse()
        data = json.loads(response.read())
        if response.status != 200 or Path(data["runtime_source_dir"]).name != self.epoch:
            raise ValueError("unexpected release")
        return data["pid"]

    def call(self, name, arguments):
        self.counter += 1
        body = dict(jsonrpc="2.0", id=self.counter, method="tools/call",
                    params=dict(name=name, arguments=arguments))
        self.http.request("POST", "/mcp", json.dumps(body), {"Content-Type": "application/json"})
        response = self.http.getresponse()
        reply = json.loads(response.read())
        if response.status != 200 or reply["id"] != self.counter:
            raise ValueError("unexpected MCP reply")
        return reply["result"]["structuredContent"]


def _handles():
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        count = wintypes.DWORD()
        if not api.GetProcessHandleCount(wintypes.HANDLE(-1), ctypes.byref(count)):
            raise ctypes.WinError(ctypes.get_last_error())
        return count.value
    return len(os.listdir("/proc/self/fd"))


def exercise(root, epoch, live):
    path = root / "leaf.py"
    path.write_bytes(source(1000))
    for i in range(149):
        (root / f"extra_{i}.py").write_bytes(b"# unrelated source\n")
    stamp = path.stat()
    if live:
        client = Live(epoch)
        call = client.call
        pid = client.pid
    else:
        from chimera_tp.omega_spine import csharp_xray as xray
        from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer

        if Path(xray.__file__).resolve().parents[2] != Path(sys.path[0]):
            raise ValueError("wrong X-Ray import")
        call = StreamableMcpServer().call_tool
        pid = os.getpid()
        original = xray._get_repo_snapshot(root)["raw"]
    batch = dict(repo=str(root), ops=[
        dict(op="file_slice", path=path.name), dict(op="outline", path=path.name),
        dict(op="regex_search", path=path.name, pattern="return"), dict(op="file_hash", paths=[path.name]),
    ])

    def observe():
        symbol = call("chimera_surgical_bundle", dict(repo=str(root), symbol="proof"))
        response = call("chimera_xray_batch", batch)
        sliced, outline, search, hashes = response["results"]
        result = dict(symbol=marker(symbol["definitions"][0]["body"]), slice=marker(sliced["content"]),
                      outline=marker(outline["symbols"][0]["name"], "tag_"),
                      regex=marker(search["hits"][0]["text"]), sha256=hashes["hashes"][path.name]["sha256"])
        if not live:
            result.update(fingerprint=xray.code_tree_fingerprint(root),
                          snapshot=marker(xray._get_repo_snapshot(root)["raw"][path].decode()),
                          standalone=marker(xray._outline_entry(path).source_text()),
                          historical=marker(xray._outline_entry(path, snapshot=original).source_text()))
        return result

    if observe()["symbol"] != 1000:
        raise ValueError("initial symbol")
    before = _handles()
    rows = []
    for n in range(1, EDITS + ALIASES + 1):
        method = "alias" if n > EDITS else ("inplace" if n % 2 else "replace")
        target = root.parent / "outside.py" if method == "alias" else path
        if method == "replace":
            target = root / "new.tmp"
        if method == "alias":
            os.link(path, target)
        target.write_bytes(source(1000 + n))
        os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        if method == "replace":
            os.replace(target, path)
        if method == "alias":
            target.unlink()
        current = path.stat()
        written = hashlib.sha256(path.read_bytes()).hexdigest()
        if current.st_size != stamp.st_size or current.st_mtime_ns != stamp.st_mtime_ns:
            raise ValueError("editor did not preserve metadata")
        start = time.perf_counter()
        observed = observe()
        elapsed = round((time.perf_counter() - start) * 1000, 4)
        rows.append(dict(i=n, method=method, mtime_ns=current.st_mtime_ns, written=written,
                         ms=elapsed, **observed))
    report = dict(epoch=epoch, live=live, pid=pid, files=150, bytes=stamp.st_size,
                  mtime_ns=stamp.st_mtime_ns, rows=rows)
    if live:
        if client.identity() != pid:
            raise ValueError("daemon changed during measurement")
        client.http.close()
    else:
        xray.trim_xray_caches(force=True)
        report["handles"] = [before, _handles()]
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--release", type=Path)
    group.add_argument("--live", metavar="EPOCH")
    parser.add_argument("--reference", action="store_true", help="retain errors in the historical arm")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("use a fresh output file")
    if args.release:
        release = args.release.resolve()
        sys.path.insert(0, str(release))
        epoch = release.name
    else:
        epoch = args.live
    with tempfile.TemporaryDirectory(prefix="chimera-xray-proof-") as folder:
        root = Path(folder).resolve() / "repo"
        root.mkdir()
        report = exercise(root, epoch, bool(args.live))
    report["summary"] = summary(report, epoch, live=bool(args.live), reference=True)
    with args.out.open("x", encoding="utf8") as out:
        json.dump(report, out, allow_nan=False, separators=(",", ":"))
    print(json.dumps(report["summary"]))
    summary(report, epoch, live=bool(args.live), reference=args.reference)


if __name__ == "__main__":
    main()
