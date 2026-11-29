"""Verify a TypeScript/Vite build on svhome against an existing local dist tree.

Run from the Chimera checkout, for example:
    python -B scripts/verify_guarded_vite_build.py E:/DEV/webSK \
        --include data/lavitak_seed.json --include data/biomechanics_baked.json

The source checkout and its dist directory are read-only inputs to this check.
"""

from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chimera_tp.adapters.vite import main, run
from chimera_tp.adapters.vite_worker import run_guest


def verify(project, includes):
    return run(project, includes, install=False)


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        run_guest()
    else:
        raise SystemExit(main())
