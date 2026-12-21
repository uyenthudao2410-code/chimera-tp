"""Run the packaged Chimera source viewer without installing it system-wide."""
from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

WHEEL = "chimera_tp-18.0.0-py3-none-win_amd64.whl"
EXPECTED = "9022438e502bafcb396b42400e5b2a1bf8f7027f161be5bd32e27f7fb3175e64"

_RUNNER = """
import sys
from pathlib import Path
target = Path(sys.argv.pop(1)).resolve()
sys.path.insert(0, str(target))
import chimera_tp
if not Path(chimera_tp.__file__).resolve().is_relative_to(target):
    raise RuntimeError("unexpected Chimera import")
from benchmarks.source_workbench import main
raise SystemExit(main())
"""


def main() -> int:
    if sys.version_info < (3, 11):
        raise SystemExit("Run with Python 3.11 or later.")
    base = Path(__file__).resolve().parents[2]
    wheel = base / "dist" / "dispatch-20261221-v4" / WHEEL
    payload = wheel.read_bytes()
    if hashlib.sha256(payload).hexdigest() != EXPECTED:
        raise SystemExit("The v4 wheel does not match this demonstration.")
    with tempfile.TemporaryDirectory(prefix="source-viewer-") as temp:
        target = Path(temp).resolve()
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            for name in archive.namelist():
                if not (target / name).resolve().is_relative_to(target):
                    raise SystemExit("Invalid wheel member path")
            archive.extractall(target)
        harness = target / "benchmarks"
        harness.mkdir()
        for name in ("__init__.py", "source_workbench.py", "batch_dispatch.py"):
            code = (base / "benchmarks" / name).read_bytes()
            with (harness / name).open("xb") as f:
                f.write(code)
        command = [sys.executable, "-I", "-X", "utf8", "-B", "-c", _RUNNER, str(target), *sys.argv[1:]]
        return subprocess.run(command).returncode


if __name__ == "__main__":
    raise SystemExit(main())
