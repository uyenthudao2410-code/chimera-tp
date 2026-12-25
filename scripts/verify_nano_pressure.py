"""Run read-only probes in an isolated Windows worker. No production restarts."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path, help="Path containing local-relay/")
    parser.add_argument("--mode", choices=("zoom", "bundle", "mixed", "patch"), default="mixed")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    repo = args.repo.resolve(strict=True)
    server = repo / "local-relay/src/server.js"
    if not server.is_file():
        parser.error("expected local-relay/src/server.js")
    if sys.platform != "win32":
        parser.error("the peak working-set measurement requires Windows")
    import psutil

    process = psutil.Process()
    begin = time.perf_counter()
    measurements = []

    def sample(stage, **extra):
        nonlocal begin
        info = process.memory_info()
        measurements.append(dict(stage=stage, rss=info.rss, peak=info.peak_wset, private=info.private,
                                 elapsed_ms=round(1000 * (time.perf_counter() - begin), 2), **extra))
        begin = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="nano-isolated-") as temporary:
        home = Path(temporary)
        os.environ.update(USERPROFILE=temporary, HOME=temporary,
                          CHIMERA_AKASHIC_DB=str(home / "evidence.sqlite"),
                          CHIMERA_NANO_JS_ADAPTER=str(repo / "local-relay/scripts/nano-ast.mjs"))
        from chimera_tp.omega_spine.runtime import OmegaSpineRuntime

        sample("import")
        runtime = OmegaSpineRuntime(ops_dir=home / "ops", ephemeral=True, enable_dotnet_build=False)
        try:
            sample("runtime")
            mcp = runtime.mcp

            def call(name, project=repo, **kwargs):
                value = mcp.call_tool("chimera_" + name, {"repo": str(project), **kwargs})
                if not value.get("ok") or any(not r.get("ok") for r in value.get("results", [])):
                    raise RuntimeError(f"probe failed: {name}/{value.get('stage')}")
                return value

            if args.mode in ("zoom", "mixed"):
                for i in range(3):
                    zoom = call("xray_batch", ops=[dict(op="nano_zoom", path="local-relay/src/server.js",
                                                       query="processResponsesRequest", where="readUpstreamText")])
                    row = zoom["results"][0]
                    sample("zoom", hit=row["cache_hit"], records=row["records"], sha256=row["sha256"])
            if args.mode in ("bundle", "mixed"):
                for symbol in ("nanoObservations", "processResponsesRequest", "extractLastPromptText",
                               "summarizeNanoUsage", "readEvidence"):
                    result = call("surgical_bundle", symbol=symbol, hops=2, max_bytes=6500)
                    sample("bundle", symbol=symbol, definitions=len(result.get("definitions", [])))
            if args.mode in ("patch", "mixed"):
                scratch = home / "scratch"
                scratch.mkdir()
                for multiplier in (1, 5, 12):
                    source = 'def sample(value):\n    return value + 1\n' + '# local\n' * 4096 * multiplier
                    call("atomic_patch", project=scratch,
                         edits=[dict(path="local.py", content=source)], dry_run=True)
                    sample("dry-run", length=len(source))
        finally:
            runtime.close()
    sample("closed")
    output = {"scope": "isolated MCP runtime, no HTTP listeners, excludes subprocesses",
              "limit": 80 * 1024**2, "mode": args.mode, "measurements": measurements,
              "peakWithinBudget": measurements[-1]["peak"] < 80 * 1024**2}
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(output, stream, indent=2)
    print(json.dumps([(r["stage"], round(r["rss"] / 2**20, 2), round(r["peak"] / 2**20, 2),
                       r["elapsed_ms"]) for r in measurements]))


if __name__ == "__main__":
    main()
