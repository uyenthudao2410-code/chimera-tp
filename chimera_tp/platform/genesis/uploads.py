"""Decode a large JSON CAS upload in a short-lived process, preserving the existing HTTP API."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path


def receive_upload(cells, source):
    from . import Rejected
    from .cells import MAX_BLOB

    with tempfile.TemporaryFile() as decoded:
        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(Path(__file__).resolve())],
                stdin=source, stdout=decoded, stderr=subprocess.DEVNULL, timeout=12, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Rejected("upload_decoder_unavailable", 503) from exc
        if proc.returncode:
            raise Rejected("upload_decoder_unavailable", 503)
        decoded.seek(0)
        header = json.loads(decoded.readline(512))
        if "error" in header:
            raise Rejected(header["error"], header["status"])
        raw = decoded.read(MAX_BLOB + 1)
        if len(raw) != header["bytes"] or len(raw) > MAX_BLOB:
            raise Rejected("invalid_decoded_upload", 502)
        return {"digest": cells.put(header["project"], raw)}


def main():
    # Use the package alongside this helper for both a source checkout and an installed wheel.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from chimera_tp.platform.genesis import Rejected, decode, label
    from chimera_tp.platform.genesis.cells import MAX_BLOB
    from chimera_tp.platform.genesis.http import WIRE_BYTES

    try:
        payload = json.loads(sys.stdin.buffer.read(WIRE_BYTES + 1))
        if not isinstance(payload, dict):
            raise Rejected("expected_json_object")
        project = label(payload.get("project", "personal"))
        raw = decode(payload.get("data"), MAX_BLOB)
        header = {"project": project, "bytes": len(raw)}
    except Rejected as exc:
        header, raw = {"error": str(exc), "status": exc.status}, b""
    except (ValueError, RecursionError):
        header, raw = {"error": "invalid_genesis_message", "status": 400}, b""
    target = sys.stdout.buffer
    target.write(json.dumps(header, separators=(",", ":")).encode("ascii") + b"\n")
    target.write(raw)


if __name__ == "__main__":
    main()
