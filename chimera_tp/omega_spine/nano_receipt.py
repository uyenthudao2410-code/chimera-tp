"""HMAC authentication for local Chimera → Trinity receipts.

Only the parent process reads this key. Keep it outside the adapter workspace.
The canonical form tags numbers by their binary64 bytes to avoid JSON exponent
and integer formatting differences between Python and JavaScript.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import secrets
import struct

_CONTEXT = b"chimera.nano.receipt.v2\0"


def key_path() -> Path:
    path = Path(os.environ.get("CHIMERA_NANO_KEY_FILE") or Path.home() / ".chimera" / "nano.key")
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("expected an absolute, non-symlink key file")
    return path


def initialize_key() -> None:
    """One-time enrollment. Never replace an existing key."""
    location = key_path()
    location.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(location, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as output:
        if os.name == "nt":
            # Protect the newly created, still empty file before writing bytes.
            import subprocess

            system = Path(os.environ["SystemRoot"]) / "System32"
            user = subprocess.check_output(
                [str(system / "whoami.exe"), "/user", "/fo", "csv", "/nh"],
                creationflags=subprocess.CREATE_NO_WINDOW,
            ).strip().rsplit(b",", 1)[-1].strip(b'"').decode("ascii")
            if not user.startswith("S-1-"):
                raise PermissionError("could not resolve local user SID")
            subprocess.run(
                [str(system / "icacls.exe"), str(location), "/inheritance:r", "/grant:r",
                 f"*{user}:(F)", "*S-1-5-18:(F)"], stdout=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW, check=True,
            )
        output.write(secrets.token_bytes(32))


def _typed(value):
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or (isinstance(value, int) and abs(value) > 2**53 - 1):
            raise ValueError("expected a finite interoperable number")
        return ["n", struct.pack(">d", value or 0).hex()]
    if isinstance(value, (list, tuple)):
        return ["a", [_typed(v) for v in value]]
    if isinstance(value, dict):
        return ["o", [[k, _typed(value[k])] for k in sorted(value)]]
    raise TypeError("unsupported receipt field")


def sign_report(report: dict) -> dict:
    location = key_path()
    if os.name != "nt" and location.stat().st_mode & 0o077:
        raise PermissionError("private key file must have mode 0600")
    key = location.read_bytes()
    if len(key) != 32 or "signature" in report:
        raise ValueError("invalid key or previously signed receipt")
    body = json.dumps(_typed(report), ensure_ascii=False, separators=(",", ":")).encode()
    signature = hmac.digest(key, _CONTEXT + body, hashlib.sha256).hex()
    return {**report, "signature": signature}
