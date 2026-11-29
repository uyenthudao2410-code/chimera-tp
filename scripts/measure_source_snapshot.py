"""A/B test the installed MCP daemon on duplicated generated assets and a small source module."""

from __future__ import annotations

import argparse
import base64
from contextlib import closing
import hashlib
import http.client
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import time

from measure_daemon_cli import request
from measure_egress_download import kernel_peak
from measure_windows_cuda_worker import read_port


ROOT = Path(__file__).resolve().parents[1]
FILES = ("chimera_tp/omega_spine/csharp_xray.py", "chimera_tp/omega_spine/source_blocks.py")


def release_fingerprint(root: Path) -> str:
    files = {}
    for path in sorted(root.rglob("*")):
        if "__pycache__" in path.parts or path.suffix in (".pyc", ".pyo") or not path.is_file():
            continue
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(256 * 1024), b""):
                digest.update(block)
        files[path.relative_to(root).as_posix()] = digest.hexdigest()
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


FOLLOW_UP_QUERIES = (("pressure_probe", "read_pressure"), ("velocity_probe", "read_velocity"))


def fixture(repo: Path, cached_snapshot: bool, *, matching_asset: bool = False, query_series: bool = False) -> dict:
    repo.mkdir()
    asset = repo / "palette.mjs"
    rng = random.Random(47)
    with asset.open("xb") as out:
        for _ in range(96):
            out.write(b"// " + base64.b64encode(rng.randbytes(65536)) + b"\n")
    for index in range(15):
        os.link(asset, repo / f"palette_copy_{index}.mjs")
    modules = []
    if matching_asset or query_series:
        modules.append(("z_palette.js", "heat_flux", "read_palette"))
    if query_series:
        modules.extend((f"z_{symbol}.js", symbol, caller) for symbol, caller in FOLLOW_UP_QUERIES)
    for filename, symbol, caller in modules:
        with asset.open("rb") as source, (repo / filename).open("xb") as dest:
            shutil.copyfileobj(source, dest)
            dest.write((f"function {symbol}() {{ return 42; }}\n"
                        f"function {caller}() {{ return {symbol}(); }}\n").encode("ascii"))
    (repo / "thermal.py").write_text(
        "def heat_flux():\n    return 42\n\ndef read_sensor():\n    return heat_flux()\n", encoding="utf-8")
    if cached_snapshot:
        # Cross the resident reader's 150-file cache threshold without changing the queried symbol.
        for index in range(151):
            (repo / f"channel_{index}.py").write_text(
                f"def calibrate(raw):\n    return raw * {(index + 1) / 256!r}\n", encoding="utf-8")
    return {"files": sum(1 for path in repo.iterdir() if path.is_file()), "matching_asset": bool(modules),
            "query_series": query_series, "asset_bytes": asset.stat().st_size,
            "logical_source_bytes": sum(p.stat().st_size for p in repo.iterdir()),
            "asset_sha256": hashlib.sha256(asset.read_bytes()).hexdigest()}


def rpc(port, message, session=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if session:
        headers["Mcp-Session-Id"] = session
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=60)) as conn:
        conn.request("POST", "/mcp", json.dumps(message).encode(), headers)
        response = conn.getresponse()
        raw = response.read(128 * 1024 + 1)
        if response.status != 200 or len(raw) > 128 * 1024:
            raise RuntimeError(f"MCP HTTP {response.status}")
        obj = json.loads(raw)
        if "error" in obj:
            raise RuntimeError(str(obj["error"]))
        return obj["result"], response.getheader("Mcp-Session-Id")


def lookup(port, session, message_id, repo, symbol, matches, pid):
    started = time.perf_counter()
    result, _ = rpc(port, {"jsonrpc": "2.0", "id": message_id, "method": "tools/call",
        "params": {"name": "chimera_surgical_bundle", "arguments": {
            "repo": str(repo), "symbol": symbol, "hops": 2, "max_bytes": 4096}}}, session)
    elapsed = time.perf_counter() - started
    packet = result["structuredContent"]
    anchors = [(row["symbol"], row["file"], row["range"]) for row in packet["callers"]]
    names = {(d["file"], d["name"]) for d in packet["definitions"]}
    if not packet["ok"] or not all(
        (path, symbol) in names and (caller, path, span) in anchors for path, caller, span in matches
    ):
        raise RuntimeError(f"lost a definition or caller for {symbol}")
    if symbol == "heat_flux" and packet["definitions"][0]["file"] != "thermal.py":
        raise RuntimeError("primary definition changed")
    return {"symbol": symbol, "seconds": round(elapsed, 4),
            "peak_bytes": kernel_peak(pid), "caller_anchors": anchors}


def measure(root: Path, repo: Path, arm: str, ops: Path, *, query_series: bool = False,
            package_dirs: tuple[Path, ...] | None = None) -> dict:
    ops.mkdir()
    config = dict(node_name="snapshot-measurement", role="server", dashboard_bind="127.0.0.1:0",
                  beam_port=0, rpc_v4_port=0, rpc_v6_port=-1, query_port=0, warp_port=-1,
                  edge_proxy_port=-1, immortal_v4_port=0, immortal_v6_port=-1, nat_punch_port=0,
                  phantom_enabled=False, peer_ipv4="", peer_ipv6="", allowed_query_roots=[str(repo)],
                  search_roots=[], edge_targets={})
    (ops / "config.json").write_text(json.dumps(config), encoding="utf-8")
    env = dict(os.environ, HOME=str(ops), USERPROFILE=str(ops), LOCALAPPDATA=str(ops), APPDATA=str(ops),
               CHIMERA_DEV_DRIVE=str(ops), GIT_OPTIONAL_LOCKS="0")
    cmd = [sys.executable, "-I", "-B", "-S", "-X", f"pycache_prefix={ops / 'bytecode'}",
           str(ROOT / "scripts/measure_daemon_cli.py"), "--service", str(root), str(ops)]
    for directory in package_dirs or ():
        cmd.extend(("--site-dir", str(directory)))
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        cmd, env=env, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as child:
        try:
            port = read_port(child)
            state = request(port, "/.well-known/chimera.json")
            if (state["pid"], state["node_name"]) != (child.pid, config["node_name"]):
                raise RuntimeError("measurement daemon identity mismatch")
            _, session = rpc(port, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-03-26", "capabilities": {},
                "clientInfo": {"name": "source-snapshot-measurement", "version": "1"}}})
            before = kernel_peak(child.pid)
            primer = None
            if package_dirs is not None:
                started = time.perf_counter()
                reply, _ = rpc(port, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                    "name": "chimera_bootstrap", "arguments": {"repo": str(repo), "max_entries": 4}}}, session)
                packet = reply["structuredContent"]
                if not packet["ok"] or Path(packet["runtime_source_dir"]).resolve() != (root / "chimera_tp").resolve():
                    raise RuntimeError("bootstrap did not use the selected private release")
                inventory = packet["primer"]["env"]["tools"]
                primer = {"ms": round((time.perf_counter() - started) * 1000, 3),
                          "packages": {k: inventory[k] for k in ("pypdf", "sqlite3", "playwright")},
                          "peak_bytes": kernel_peak(child.pid)}
            matches = [("thermal.py", "read_sensor", "4-5")]
            if (repo / "z_palette.js").is_file():
                matches.append(("z_palette.js", "read_palette", "98-98"))
            cases = [("heat_flux", matches)]
            if query_series:
                for name, caller in FOLLOW_UP_QUERIES:
                    cases.append((name, [(f"z_{name}.js", caller, "98-98")]))
                cases.append(cases[0])
            queries = [lookup(port, session, idx, repo, name, paths, child.pid)
                       for idx, (name, paths) in enumerate(cases, start=3 if primer is not None else 2)]
            peak = kernel_peak(child.pid)
            beacon = request(port, "/.well-known/chimera.json")
            measured = {"arm": arm, "pid": child.pid, "baseline_peak_bytes": before,
                        "peak_bytes": peak, "beacon_peak_bytes": beacon["zero_weight"]["daemon_peak_rss_bytes"],
                        "seconds": round(sum(q["seconds"] for q in queries), 4),
                        "caller_anchors": queries[0]["caller_anchors"], "queries": queries}
            if primer is not None:
                measured["primer"] = primer
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=12)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait(timeout=5)
        if child.returncode:
            raise RuntimeError(f"private daemon exited {child.returncode}")
    return dict(measured, exit=child.returncode)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--cached-snapshot", action="store_true",
                        help="Exercise the repo-size branch that retains snapshots between requests.")
    parser.add_argument("--matching-asset", action="store_true",
                        help="Require an actual definition and caller inside a large JavaScript asset.")
    parser.add_argument("--query-series", action="store_true",
                        help="Query three large generated modules and revisit the first in the same daemon.")
    parser.add_argument("--prime-with-installed-packages", action="store_true",
                        help="Run MCP bootstrap before the reads, with this interpreter's package directories visible.")
    args = parser.parse_args()
    files = FILES
    package_dirs = None
    if args.prime_with_installed_packages:
        files += ("chimera_tp/platform/mnemosyne.py",)
        package_dirs = tuple(dict.fromkeys(
            p.resolve() for p in map(Path, sys.path) if p.name in ("site-packages", "dist-packages") and p.is_dir()
        ))
    ref = args.reference.resolve(strict=True)
    if not (ref / "chimera_tp/cli.py").is_file():
        parser.error("reference must be an installed release")
    with tempfile.TemporaryDirectory(prefix="chimera-snapshot-ab-") as directory:
        temp = Path(directory)
        frozen = temp / "reference"
        candidate = temp / "candidate"
        shutil.copytree(ref, frozen, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
        snapshot_hash = release_fingerprint(frozen)
        if release_fingerprint(ref) != snapshot_hash:
            raise RuntimeError("the installed release changed while capturing the benchmark reference")
        shutil.copytree(frozen, candidate)
        for name in files:
            shutil.copyfile(ROOT / name, candidate / name)
        repo = temp / "fixture"
        corpus = fixture(repo, args.cached_snapshot, matching_asset=args.matching_asset, query_series=args.query_series)
        rows = [measure(frozen if arm == "A" else candidate, repo, arm, temp / f"run_{index}",
                        query_series=args.query_series, package_dirs=package_dirs)
                for index, arm in enumerate("ABBA")]
        if release_fingerprint(ref) != snapshot_hash:
            raise RuntimeError("the serving release changed during the measurement")
        return {"fixture": corpus, "interpreter": sys.version, "baseline": str(ref),
                "reference_tree_sha256": snapshot_hash,
                "candidate_files": {n: hashlib.sha256((candidate / n).read_bytes()).hexdigest() for n in files},
                "package_dirs": [str(p) for p in package_dirs] if package_dirs is not None else None,
                "runs": rows}


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False))
