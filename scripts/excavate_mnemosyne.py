#!/usr/bin/env python3
"""CHIMERA-MNEMOSYNE Transcript Excavator CLI (Windows & Linux, 100% stdlib).

Runs zero-Google-token incremental excavation over Antigravity conversation
transcripts (`*/.system_generated/logs/transcript.jsonl`) and migrates legacy
CHIMERA SQLite tables (`immune_rules`, `immune_antibodies`, `handoff_capsules`)
into `mnemosyne.sqlite` with strict PII/secret/non-loopback IPv4 scrubbing.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any


_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from chimera_tp.omega_spine.mnemosyne_cortex import MnemosyneCortex  # noqa: E402


def _default_brain_dir() -> Path:
    home = Path.home()
    # Prefer active T3 Antigravity ACP brain directories first (choose richest if multiple provider hashes exist)
    t3_root = home / ".t3" / "userdata" / "providers" / "antigravity"
    if t3_root.is_dir():
        t3_brains = [
            b
            for b in sorted(t3_root.glob("*/antigravity-acp/brain"))
            if b.is_dir() and list(b.glob("*/.system_generated/logs/transcript.jsonl"))
        ]
        if t3_brains:
            return max(
                t3_brains,
                key=lambda d: len(list(d.glob("*/.system_generated/logs/transcript.jsonl"))),
            )

    gemini_brain = home / ".gemini" / "antigravity" / "brain"
    if gemini_brain.is_dir():
        return gemini_brain
    return gemini_brain


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Excavate Antigravity transcripts & legacy CHIMERA SQLite stores into CHIMERA-MNEMOSYNE."
    )
    parser.add_argument(
        "--brain-dir",
        type=Path,
        default=None,
        help="Path to Antigravity brain directory containing */.system_generated/logs/transcript.jsonl",
    )
    parser.add_argument(
        "--chimera-home",
        type=Path,
        default=None,
        help="Path to CHIMERA home directory (default: ~/.chimera)",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Target mnemosyne.sqlite path (default: <chimera-home>/mnemosyne.sqlite)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=200,
        help="Maximum number of transcripts to scan (default: 200)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit structured JSON output",
    )
    args = parser.parse_args(argv)

    chimera_home = (args.chimera_home or (Path.home() / ".chimera")).expanduser()
    brain_dir = (args.brain_dir or _default_brain_dir()).expanduser()
    db_path = (args.db or (chimera_home / "mnemosyne.sqlite")).expanduser()

    cortex = MnemosyneCortex(db_path=db_path)
    try:
        exc_result = cortex.excavate_transcripts(
            brain_dir,
            legacy_chimera_dir=chimera_home,
            limit=max(1, int(args.limit)),
        )
        status = cortex.status()
        privacy_audit = cortex.audit_privacy()
    finally:
        cortex.close()

    payload: dict[str, Any] = {
        "ok": bool(exc_result.get("ok") and privacy_audit.get("ok")),
        "excavation": exc_result,
        "status": status,
        "privacy_audit": privacy_audit,
    }

    if args.as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(
            f"[CHIMERA-MNEMOSYNE] db={status['db_path']} "
            f"scanned={exc_result['sessions_scanned']} "
            f"excavated={exc_result['sessions_excavated']} "
            f"skipped={exc_result['sessions_skipped']} "
            f"legacy_migrated={exc_result['legacy_migrated']} "
            f"active_memories={status['active_memories']} "
            f"by_tier={status['counts_by_tier']} "
            f"privacy_ok={privacy_audit['ok']}"
        )

    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
