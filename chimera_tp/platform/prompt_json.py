"""Decode UTF-8 requests and hash their canonical JSON with bounded scratch space.

The upstream always gets the original bytes unless a separate, explicit
transformation changes the request. The hashes use the exact JSON encoding
already recorded by the prefix ledger, including its field insertion order.
"""
from __future__ import annotations

import codecs
import hashlib
from itertools import islice
import json
import re
from typing import Any, Iterator

_BLOCK = 16 * 1024
_SPARSE_MIN = 256 * 1024
_ASCII = bytes(range(128))
# Keep the first code point outside the repeat so the regexp engine can
# search for it without starting a repeat at every ASCII character.
_WIDE = re.compile(r"[^\x00-\x7f][^\x00-\x7f]*")
_TEXT_BLOCK = 4096
_UNESCAPED = bytes(i for i in range(32, 128) if i not in (34, 92))
_SLASH_WIDE = re.compile(rb"\\[\x80-\xff]")
_CANON = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _escape(match: re.Match[str]) -> str:
    # Use the standard encoder for surrogate pairs and supplementary planes.
    return json.encoder.encode_basestring_ascii(match[0])[1:-1]


def _text(raw: bytes) -> str:
    """Keep large, mostly ASCII wire documents narrow in CPython.

    A single non-BMP character can widen the *whole* decoded document to
    four bytes per character in addition to the strings created by loads().
    Escape sparse runs as JSON code points in bounded decoder blocks. Avoid
    expanding dense text, and leave backslash-adjacent runs to the original
    parser so an invalid JSON escape cannot turn into a valid one.
    """
    if len(raw) < _SPARSE_MIN or raw.isascii():
        return raw.decode("utf-8")
    # Count only mixed blocks. A bounded prepass avoids allocating a second
    # request-sized bytes object, or expanding a dense document before noticing
    # its density. Include the preceding byte in the invalid escape check.
    remaining = len(raw) // 32
    for i in range(0, len(raw), _TEXT_BLOCK):
        block = raw[i:i + _TEXT_BLOCK]
        if not block.isascii():
            remaining -= len(block.translate(None, _ASCII))
            if remaining < 0 or _SLASH_WIDE.search(raw, max(0, i - 1), i + len(block)):
                return raw.decode("utf-8")
    decode = codecs.getincrementaldecoder("utf-8")().decode
    pieces = []
    for i in range(0, len(raw), _TEXT_BLOCK):
        part = decode(raw[i:i + _TEXT_BLOCK], final=i + _TEXT_BLOCK >= len(raw))
        pieces.append(part if part.isascii() else _WIDE.sub(_escape, part))
    return "".join(pieces)


def loads(raw: bytes) -> Any:
    return json.loads(_text(raw)) if raw else {}


def _quoted(value: str) -> Iterator[bytes]:
    if len(value) <= _BLOCK:
        yield json.encoder.encode_basestring(value).encode("utf-8", "ignore")
        return
    yield b'"'
    for i in range(0, len(value), _BLOCK):
        chunk = value[i:i + _BLOCK]
        # Only pass through bytes for which encode_basestring is the identity.
        # Reject common escaped characters before scanning for other controls.
        if chunk.isascii() and "\n" not in chunk and '"' not in chunk and "\\" not in chunk:
            data = chunk.encode("ascii")
            if not data.translate(None, _UNESCAPED):
                yield data
                continue
        escaped = json.encoder.encode_basestring(chunk)
        yield escaped[1:-1].encode("utf-8", "ignore")
    yield b'"'


def _parts(value: Any) -> Iterator[bytes]:
    if isinstance(value, str):
        yield from _quoted(value)
    elif isinstance(value, list):
        yield b"["
        for i, item in enumerate(value):
            if i:
                yield b","
            yield from _parts(item)
        yield b"]"
    elif isinstance(value, dict):
        yield b"{"
        for i, key in enumerate(sorted(value)):
            if i:
                yield b","
            yield from _quoted(key)
            yield b":"
            yield from _parts(value[key])
        yield b"}"
    else:
        # Keep the stdlib spelling of numbers, booleans, and null.
        yield _CANON.encode(value).encode("utf-8", "ignore")


def _item(value: Any, fields: dict[str, str]) -> tuple[str, int]:
    """Feed each serialized value to the item and field digests in one pass."""
    whole = hashlib.blake2s(digest_size=8)
    size = 0
    if not isinstance(value, dict) or not fields:
        for chunk in _parts(value):
            size += len(chunk)
            whole.update(chunk)
        return whole.hexdigest(), size
    whole.update(b"{")
    for i, key in enumerate(sorted(value)):
        if i:
            whole.update(b",")
        for chunk in _quoted(key):
            size += len(chunk)
            whole.update(chunk)
        whole.update(b":")
        field = hashlib.blake2s(digest_size=8) if key in fields else None
        for chunk in _parts(value[key]):
            size += len(chunk)
            whole.update(chunk)
            if field is not None:
                field.update(chunk)
        if field is not None:
            fields[key] = field.hexdigest()
    whole.update(b"}")
    # Braces, colons and separators have one UTF-8 byte each.
    size += 2 + len(value) + max(0, len(value) - 1)
    return whole.hexdigest(), size


def digest_items(items: list[Any]) -> tuple[list[str], list[dict[str, Any]]]:
    digests = []
    metas = []
    for i, item in enumerate(items):
        fields = dict.fromkeys(islice(item, 16), "") if i < 256 and isinstance(item, dict) else {}
        digest, size = _item(item, fields)
        digests.append(digest)
        if i < 256:
            role = (item.get("role") or item.get("type") or "") if isinstance(item, dict) else ""
            metas.append({
                "role": str(role)[:32],
                "est_tokens": max(1, size // 4),
                "field_hashes": {key[:32]: value for key, value in fields.items()},
            })
    return digests, metas
