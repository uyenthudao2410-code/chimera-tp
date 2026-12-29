"""Compare bootstrap handlers from two trusted checkouts on the same local evidence.

Run from the candidate checkout. Only the three profiled modules differ.
This measures the handler, excluding transport, interpreter launch and imports.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import sqlite3
import statistics
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from chimera_tp.platform import mnemosyne
from chimera_tp.omega_spine import akashic_cortex


def module(root: Path, namespace: str, label: str, sources: dict):
    path = root.joinpath(*namespace.split(".")).with_suffix(".py")
    sources[namespace] = hashlib.sha256(path.read_bytes()).hexdigest()
    name = namespace + "_" + label
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def prepare(stack, root, label, backup, raw, folder):
    sources = {}
    memory = module(root, "chimera_tp.platform.mnemosyne", label, sources)
    cortex_mod = module(root, "chimera_tp.omega_spine.akashic_cortex", label, sources)
    server_mod = module(root, "chimera_tp.omega_spine.streamable_mcp", label, sources)
    target = folder / (label + ".sqlite")
    with closing(sqlite3.connect(target)) as db:
        backup.backup(db)
    cortex = cortex_mod.AkashicCortex(target)
    stack.callback(cortex.close)
    core = memory.MnemosyneCore(ephemeral=True)
    stack.callback(core.close)
    core.raw._conn.close()
    # Separate handles, same WAL snapshot. No edits to the live history.
    core.raw._conn = sqlite3.connect(raw.as_uri() + "?mode=ro", uri=True, timeout=2)
    core.raw._conn.execute("BEGIN")
    snapshot = core.raw._conn.execute("SELECT count(*), max(rowid) FROM raw_chunks").fetchone()
    server = server_mod.StreamableMcpServer(cortex=cortex)
    return core, server, sources, snapshot


def measure(repo, core, server):
    with patch.object(mnemosyne, "get_mnemosyne_core", return_value=core):
        start = time.perf_counter_ns()
        result = server._tool_bootstrap({"repo": str(repo), "quick": False})
        elapsed = (time.perf_counter_ns() - start) / 1e6
    if not result["ok"] or not result["primer"].get("env") or not result["quota_radar"]:
        raise RuntimeError("missing bootstrap evidence")
    return {
        "ms": round(elapsed, 3),
        "bytes": len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()),
        "capsules": len(result["akashic_capsules"]),
        "repairs": len(result["immune_antibodies"]),
        "previews": len(result["primer"]["raw_recall"]),
        "git_checked": bool(result["git"].get("status_checked")),
        **({"phase_ms": result["phase_ms"]} if "phase_ms" in result else {}),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--base", required=True, type=Path, help="Trusted matching release root")
    parser.add_argument("--pairs", type=int, default=12, choices=range(2, 51))
    args = parser.parse_args()
    repo = args.repo.resolve(strict=True)
    raw = (mnemosyne._dev_drive_mnemosyne_dir() / "akashic_raw.sqlite").resolve(strict=True)
    database = akashic_cortex._default_db_path().resolve(strict=True)
    roots = {"before": args.base.resolve(strict=True), "after": ROOT}
    samples = {key: [] for key in roots}
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        copy = stack.enter_context(closing(sqlite3.connect(":memory:")))
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            db.backup(copy)
        arms = {key: prepare(stack, root, key, copy, raw, Path(tmp)) for key, root in roots.items()}
        if arms["before"][3] != arms["after"][3]:
            raise RuntimeError("history changed during snapshot setup")
        for pair in range(args.pairs + 1):
            for key in (list(arms) if pair % 2 == 0 else list(reversed(arms))):
                core, server, _, _ = arms[key]
                samples[key].append(measure(repo, core, server))
        report = {"pairs": args.pairs, "rows": arms["before"][3][0], "inferenceRequests": 0,
                  "first_sample_excluded": True, "unit": "ms"}
        for key, values in samples.items():
            times = sorted(r["ms"] for r in values[1:])
            report[key] = {
                "sources": arms[key][2],
                "first": values[0], "warm": values[1:],
                "p50": statistics.median(times), "p95": times[math.ceil(len(times) * 0.95) - 1],
            }
        report["faster"] = sum(new["ms"] < old["ms"]
                               for old, new in zip(samples["before"][1:], samples["after"][1:]))
        print(json.dumps(report, separators=(",", ":")))


if __name__ == "__main__":
    main()
