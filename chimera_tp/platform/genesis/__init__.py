"""Versioned wire contracts for capability routing on the existing Chimera anchor."""

from __future__ import annotations

from .._blake2 import blake2s


class Rejected(ValueError):
    def __init__(self, reason: str, status: int = 400):
        super().__init__(reason)
        self.status = status


def canonical(value) -> bytes:
    import json
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def digest(raw: bytes) -> str:
    return blake2s(raw).hexdigest()


def hex_id(value) -> str:
    import re
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise Rejected("expected_32_byte_hex")
    return value


def label(value) -> str:
    import re
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value):
        raise Rejected("invalid_project_or_label")
    return value


def number(value, low: float, high: float, name: str):
    import math
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise Rejected("invalid_" + name)
    return value


def integer(value, low: int, high: int, name: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise Rejected("invalid_" + name)
    return value


def fields(obj, required=(), optional=()):
    if not isinstance(obj, dict) or not set(required) <= obj.keys() <= set(required) | set(optional):
        raise Rejected("invalid_fields")
    return obj


def encode(raw: bytes) -> str:
    import base64
    return base64.b64encode(raw).decode("ascii")


def decode(value, maximum: int) -> bytes:
    import base64
    if not isinstance(value, str) or len(value) > ((maximum + 2) // 3) * 4:
        raise Rejected("invalid_blob_size", 413)
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise Rejected("invalid_base64") from exc
    if len(raw) > maximum:
        raise Rejected("invalid_blob_size", 413)
    return raw
