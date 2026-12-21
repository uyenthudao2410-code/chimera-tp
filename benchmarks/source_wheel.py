"""Run the multi-project sequence using only the chosen, unpacked local wheel."""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from .source_audit import check

_DRIVER = """
import json
import sys
from pathlib import Path

root = Path.cwd().resolve(strict=True)
site, harness, variant, count, sha, out, *projects = sys.argv[1:]
sys.path.insert(0, str(root))
sys.path.extend([site, harness])
import chimera_tp
assert Path(chimera_tp.__file__).resolve().is_relative_to(root)
import os
os.environ["CHIMERA_BATCH_MODE"] = "lab"
from benchmarks.source_sequence import invoke
from chimera_tp.omega_spine import streamable_mcp

assert Path(streamable_mcp.__file__).resolve().is_relative_to(root)
assert (root / "chimera_tp/platform/source_views.py").exists() == (variant == "v4")
report = invoke([Path(p).resolve(strict=True) for p in projects], int(count), variant)
loaded = set()
for key, module in list(sys.modules.items()):
    if not key.startswith("chimera_tp."):
        continue
    file = getattr(module, "__file__", None)
    if file:
        path = Path(file).resolve()
        assert path.is_relative_to(root), key
        loaded.add(path.relative_to(root).as_posix())
assert "chimera_tp/omega_spine/streamable_mcp.py" in loaded
if variant == "v4":
    assert "chimera_tp/omega_spine/source_scan.py" in loaded
    assert "chimera_tp/platform/source_views.py" in loaded
report["wheel"] = dict(version=chimera_tp.__version__, sha256=sha,
                       loaded_modules=len(loaded), isolated=bool(sys.flags.isolated))
with Path(out).open("x", encoding="utf-8") as stream:
    json.dump(report, stream, indent=2)
    stream.write("\\n")
print(json.dumps({k: report.get(k) for k in (
    "wheel", "variant", "queries", "wall_ns", "posts", "sessions", "process_peak_mib")}))
"""


def verify_wheel(archive):
    check(archive.testzip() is None, "CRC")
    names = archive.namelist()
    check(len(set(names)) == len(names), "duplicate wheel entry")
    record, = [name for name in names if name.endswith(".dist-info/RECORD")]
    verified = set()
    for name, digest, count in csv.reader(io.StringIO(archive.read(record).decode())):
        check(name not in verified, "repeated RECORD row")
        verified.add(name)
        if name == record:
            check(not digest and not count, "unexpected RECORD digest")
            continue
        data = archive.read(name)
        expected = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        check(len(data) == int(count) and digest == "sha256=" + expected, "RECORD hash")
    check(set(names) == verified, "missing RECORD row")
    return len(verified) - 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", type=Path, nargs="+")
    parser.add_argument("--wheel", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--variant", required=True, choices=("v3", "v4"))
    parser.add_argument("--queries", type=int, default=300)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    roots = [p.resolve(strict=True) for p in args.roots]
    if (len(roots) not in (4, 5) or len(set(roots)) != len(roots) or args.out.exists()
            or not 5 <= args.queries <= 400):
        parser.error("expected four or five roots, a new output and 5..400 queries")
    import psutil

    payload = args.wheel.read_bytes()
    sha = hashlib.sha256(payload).hexdigest()
    check(sha == args.sha256, "wheel mismatch")
    with tempfile.TemporaryDirectory(prefix="chimera-isolated-wheel-") as temp:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            print(verify_wheel(archive), "verified RECORD rows", flush=True)
            root = Path(temp).resolve()
            for name in archive.namelist():
                check((root / name).resolve().is_relative_to(root), "bad member path")
            archive.extractall(root)
        check(not (root / "benchmarks").exists(), "unexpected bundled benchmark")
        psutil_root = Path(psutil.__file__).resolve().parents[1]
        harness = Path(__file__).resolve().parents[1]
        new_report = root / "output.json"
        subprocess.run([sys.executable, "-I", "-B", "-c", _DRIVER, str(psutil_root), str(harness),
                        args.variant, str(args.queries), sha, str(new_report), *map(str, roots)],
                       cwd=root, check=True, timeout=1200)
        data = new_report.read_bytes()
        check(json.loads(data)["wheel"]["isolated"] is True, "expected isolated process")
    with args.out.open("xb") as stream:
        stream.write(data)


if __name__ == "__main__":
    main()
