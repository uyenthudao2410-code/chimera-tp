"""Submit a Vite build through PHANTOM and verify or install its output at the caller."""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile

from ..platform.agent_workspace import LeaseBusy
from ..platform.guarded_build import submit
from . import vite_output, vite_worker as worker

WEB_CONFIG = ("index.html", "package.json", "package-lock.json", "tsconfig.json", "vite.config.ts")
JOB_POLICY = {"job_memory_mib": 768, "job_disk_mib": 512, "runtime_seconds": 210}


def inputs(root, includes, *, copy_to=None):
    names = {"web/" + name for name in WEB_CONFIG}
    for folder in ("web/src", "web/public"):
        directory = worker.under(root, folder)
        for path in directory.rglob("*"):
            name = path.relative_to(root).as_posix()
            worker.under(root, name)
            if path.is_file():
                names.add(name)
    reserved = {"worker.py", "inputs.json", "result.zip"}
    for name in includes:
        worker.under(root, name)
        if name in reserved:
            raise ValueError("project input collides with build metadata")
        names.add(name)
    if not root.joinpath("web/src").is_dir() or not root.joinpath("web/public").is_dir():
        raise FileNotFoundError("web/src and web/public must exist")
    manifest = {}
    for name in sorted(names):
        source = worker.under(root, name)
        if copy_to is not None:
            target = worker.under(copy_to, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            source = target
        manifest[name] = worker.file_digest(source)
    return manifest


def run(project, includes, *, install=False, expected_dist=None):
    root = Path(project).resolve(strict=True)
    web = worker.under(root, "web")
    output = worker.under(web, "dist")
    guard = vite_output.output_lock(web) if install else contextlib.nullcontext()
    with guard as state, tempfile.TemporaryDirectory(prefix="chimera-vite-input-") as temp:
        initial = worker.inventory(output) if output.exists() else None
        if expected_dist is not None and (initial is None or worker.tree_digest(initial) != expected_dist):
            return {"ok": False, "state": "deferred", "error": "reference_dist_changed"}
        if initial is None and not install:
            raise FileNotFoundError(f"no reference build at {output}")
        staged = Path(temp).resolve()
        manifest = inputs(root, includes, copy_to=staged)
        input_digest = worker.tree_digest(manifest)
        (staged / "inputs.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
        shutil.copyfile(worker.__file__, staged / "worker.py")
        command = "python3 -I -B -S worker.py" + (" --return-tree" if install else "")
        job = submit(command, cwd=staged, expected_ssh_route="phantom_ssh", timeout_s=190, sync=True,
                     reuse=False, admission_policy=JOB_POLICY, artifacts=["result.zip"] if install else [])
        report = {key: job.get(key) for key in ("ok", "state", "error", "attempt_id", "ssh_route",
                  "snapshot", "exit_code", "elapsed_end_to_end_ms", "runtime_guard", "guard_trip", "stderr")}
        report["source_sha256"] = input_digest
        report["reference_sha256"] = worker.tree_digest(initial) if initial is not None else None
        rows = []
        for line in (job.get("stdout") or "").splitlines():
            if line.strip():
                rows.append(json.loads(line) if line.startswith("{") else line)
        report["guest_output"] = rows
        if not job.get("ok"):
            return report
        structured = [row for row in rows if isinstance(row, dict)]
        if (not structured or structured[0].get("source_sha256") != input_digest
                or job.get("ssh_route") != "phantom_ssh"):
            return {**report, "ok": False, "state": "failed", "error": "build_input_or_route_mismatch"}
        result = structured[-1]
        if expected_dist is not None and result.get("output_sha256") != expected_dist:
            return {**report, "ok": False, "state": "failed", "error": "pinned_output_differs"}
        if not install:
            matches = (result.get("output_sha256") == report["reference_sha256"]
                       and result.get("files") == len(initial))
            return {**report, "ok": matches, "state": "completed" if matches else "failed", "matches_reference": matches,
                    "error": None if matches else "verification_mismatch"}
        with tempfile.TemporaryDirectory(prefix="candidate-", dir=state) as candidate:
            dest = Path(candidate)
            transfer = vite_output.restore(job["artifacts"]["result.zip"], staged / "web/public", dest,
                                           input_sha256=input_digest, output_sha256=result["output_sha256"])
            if transfer["files"] != result["files"] or inputs(root, includes) != manifest:
                return {**report, "ok": False, "state": "deferred", "error": "build_inputs_or_file_count_changed"}
            transfer["state"] = vite_output.install(dest, output, state, initial)
        report["output"] = transfer
        return report


def check_local_anchor():
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", 9780, timeout=2)) as conn:
        conn.request("GET", "/.well-known/chimera.json")
        resp = conn.getresponse()
        if resp.status != 200:
            raise ValueError(f"Chimera discovery failed with HTTP {resp.status}")
        beacon = json.loads(resp.read(512 * 1024))
        if beacon.get("ok") is not True or beacon.get("peer_name") != "svhome":
            raise ValueError("Chimera discovery did not identify the configured build peer")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--include", action="append", default=[])
    parser.add_argument("--install", action="store_true", help="Return generated files to web/dist")
    parser.add_argument("--npm", action="store_true", help="Use the project's declared extra inputs and install")
    args = parser.parse_args(argv)
    try:
        if args.npm:
            try:
                check_local_anchor()
            except ConnectionRefusedError:
                return 69
            package = json.loads((args.project / "web/package.json").read_bytes())
            includes = package["chimeraBuild"]["extraInputs"]
            if not isinstance(includes, list) or not all(isinstance(item, str) for item in includes):
                raise ValueError("chimeraBuild.extraInputs must be a list of project-relative files")
        else:
            includes = args.include
        result = run(args.project, includes, install=args.npm or args.install,
                     expected_dist=os.environ.get("CHIMERA_VITE_EXPECT_DIST_SHA256"))
    except LeaseBusy:
        result = {"ok": False, "state": "deferred", "error": "project_build_already_running"}
    except (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile) as exc:
        result = {"ok": False, "state": "failed", "error": str(exc)}
    print(json.dumps(result, ensure_ascii=True))
    if result["ok"]:
        return 0
    return 75 if result.get("state") in {"deferred", "interrupted"} else 1


if __name__ == "__main__":
    sys.exit(main())
