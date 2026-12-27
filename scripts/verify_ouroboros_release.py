"""Verify an installed Ouroboros wheel, a pinned shadow receipt and offline GPU receipts.

Run with the installed Python in isolated mode (-I). The verifier never creates
a Colab session or imports the numerical worker. A wheel hash and the shadow
public key must be supplied by the operator through a trusted channel.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile

import chimera_tp
from chimera_tp.platform.frontier.ouroboros import shadow, status
from chimera_tp.platform.frontier.ouroboros.colab_job import SOURCE_REVISION, build_job, verify_result


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check_package(path, expected, repo):
    blob = path.read_bytes()
    if digest(blob) != expected.lower():
        raise ValueError("wheel SHA-256 mismatch")
    installed = Path(chimera_tp.__file__).resolve().parent
    if installed == (repo / "chimera_tp").resolve():
        raise ValueError("use python -I with the wheel installed outside the source package")
    count = matches = 0
    integration = {
        "chimera_tp/__init__.py", "chimera_tp/cli.py", "chimera_tp/native.py",
        "chimera_tp/omega_spine/agent_cycle.py", "chimera_tp/omega_spine/context_harness.py",
        "chimera_tp/platform/frontier/engine.py", "chimera_tp/platform/mnemosyne.py",
        "chimera_tp/platform/noosphere_organism.py", "chimera_tp/platform/immortal_relay.py",
    }
    checked = set()
    with ZipFile(io.BytesIO(blob)) as archive:
        entries = archive.namelist()
        record = f"chimera_tp-{chimera_tp.__version__}.dist-info/RECORD"
        if len(set(entries)) != len(entries) or record not in entries:
            raise ValueError("unexpected distribution")
        table = list(csv.reader(io.StringIO(archive.read(record).decode())))
        if sorted(row[0] for row in table) != sorted(entries):
            raise ValueError("wheel member manifest mismatch")
        for name, checksum, length in table:
            if name == record:
                continue
            data = archive.read(name)
            encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
            if checksum != "sha256=" + encoded or int(length) != len(data):
                raise ValueError("invalid RECORD entry " + name)
            if name.startswith("chimera_tp/"):
                local = (installed.parent / name).resolve(strict=True)
                if not local.is_relative_to(installed) or data != local.read_bytes():
                    raise ValueError("installation mismatch " + name)
                count += 1
            package_source = name.startswith("chimera_tp/platform/frontier/ouroboros/") and name.endswith(".py")
            if package_source or name in integration:
                if data.replace(b"\r\n", b"\n") != (repo / name).read_bytes().replace(b"\r\n", b"\n"):
                    raise ValueError("source mismatch " + name)
                if package_source:
                    matches += 1
                else:
                    checked.add(name)
    if checked != integration:
        raise ValueError("missing integration sources")
    sources = list((repo / "chimera_tp/platform/frontier/ouroboros").glob("*.py"))
    if matches != len(sources) or not matches:
        raise ValueError("incomplete Ouroboros package")
    return {"file": path.name, "sha256": digest(blob), "bytes": len(blob),
            "package_files_checked": count, "ouroboros_sources_checked": matches,
            "integration_sources_checked": len(checked)}


def check_trial(path):
    from chimera_tp.platform.frontier.ouroboros.colab import Trial

    data = path.read_bytes()
    report = json.loads(data)
    if not isinstance(report, dict) or report.get("schema") != "chimera.ouroboros.colab.v1":
        raise ValueError("invalid Colab schema")
    trial = Trial(report["kind"], report["gpu"], report["max_cu"])
    before, after = report["before"], report["after"]
    if (report["ok"] is not True or report["state"] != "completed"
            or report["released"] is not True or report["runtime_ready"] is not True
            or report["rc"] != 0 or report["source"] != SOURCE_REVISION
            or report["deadline_s"] != trial.seconds
            or not re.fullmatch("ouro-[0-9a-f]{14}", report["session"])
            or not re.fullmatch("[0-9a-f]{64}", report["job_sha256"])
            or any(r["active_assignments"] or r["usage_rate_hr"] for r in (before, after))
            or not 0 < report["elapsed_s"] <= trial.seconds + 140
            or report["meter_delta_cu"] != round(before["balance_cu"] - after["balance_cu"], 4)
            or not 0 <= report["meter_delta_cu"] <= trial.max_cu):
        raise ValueError("invalid lifecycle or billing observation")
    if digest(build_job(trial.kind, report["session"]).encode()) != report["job_sha256"]:
        raise ValueError("different Colab payload from this build")
    result = verify_result(report["result"], report["session"], trial.kind, trial.gpu)
    return {"sha256": digest(data), "kind": trial.kind, "gpu": result["gpu"],
            "job_sha256": report["job_sha256"], "job_matches_build": True,
            "meter_delta_cu": report["meter_delta_cu"], "released": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--shadow", type=Path, required=True)
    parser.add_argument("--verify-key", required=True)
    parser.add_argument("--colab", type=Path, action="append", default=[])
    parser.add_argument("--lab", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    info = status()
    package = check_package(args.wheel, args.sha256, repo)
    ab = json.loads(args.shadow.read_bytes())
    signed = shadow.verify(ab, args.verify_key)
    lab_bytes = args.lab.read_bytes()
    lab = json.loads(lab_bytes)
    if (lab["chimera_tp"] != chimera_tp.__version__ or ab["payload"]["chimera_tp"] != chimera_tp.__version__
            or lab["ok"] is not True or set(lab["results"]) != set(info["experiments"])
            or any(row["ok"] is not True for row in lab["results"].values())):
        raise ValueError("missing experiment or mismatched versions")
    trials = [check_trial(path) for path in args.colab]
    heavy = {"numpy", "torch", "transformers"} & set(sys.modules)
    if heavy or info["auto_activated"]:
        raise RuntimeError("unexpected activation or numerical import")
    result = {
        "ok": True, "package_version": chimera_tp.__version__, "wheel": package,
        "shadow": signed, "lab_sha256": digest(lab_bytes), "lab_count": len(lab["results"]),
        "colab": trials, "auto_activated": False, "heavy_imports": sorted(heavy),
    }
    payload = json.dumps(result, allow_nan=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="\n") as dest:
            dest.write(payload + "\n")
    print(payload)


if __name__ == "__main__":
    main()
