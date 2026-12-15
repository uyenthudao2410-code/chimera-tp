"""The low-memory path must retain the wire parser and prefix ledger semantics."""
from __future__ import annotations

import hashlib
import json
import random

import pytest

from chimera_tp.platform import prompt_json as prompt


def previous(items):
    def encoded(value):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf8", "ignore")

    def digest(raw):
        return hashlib.blake2s(raw, digest_size=8).hexdigest()

    blobs = [encoded(item) for item in items]
    meta = []
    for item, blob in zip(items[:256], blobs):
        attrs = item if isinstance(item, dict) else {}
        meta.append(dict(role=str(attrs.get("role") or attrs.get("type") or "")[:32],
                         est_tokens=max(1, len(blob) // 4),
                         field_hashes={str(k)[:32]: digest(encoded(attrs[k])) for k in list(attrs)[:16]}))
    return [digest(blob) for blob in blobs], meta


@pytest.mark.parametrize("delta", [-3, -2, -1, 0, 1, 2, 3])
@pytest.mark.parametrize("glyph", ["\u00e9", "\u20ab", "\U0001f3af", "\U0010ffff"])
def test_multibyte_across_decoder_boundary(delta, glyph):
    prefix = b'{"messages":[{"role":"user","content":"'
    raw = prefix + b"X" * (prompt._BLOCK - len(prefix) + delta)
    raw += glyph.encode() + (b'y' * prompt._SPARSE_MIN) + b'\\n\\t\\u00e9"}]}'
    assert prompt._text(raw).isascii()
    assert prompt.loads(raw) == json.loads(raw.decode("utf8"))


@pytest.mark.parametrize("fragment", [
    b"\xf0\x9f", b"\xe0\x80\xaf", b"\xc0\xaf", b"\xed\xa0\x80", b"\xff",
    b"\\\xc3\xa9", b"\\\xf0\x9f\x8e\xaf", b"\\u12\xc3\xa934", b"\x01",
])
def test_invalid_utf8_or_json_never_becomes_a_valid_escape(fragment):
    raw = b'{"text":"' + b'X' * prompt._SPARSE_MIN + fragment + b'"}'
    with pytest.raises((ValueError, UnicodeError)):
        json.loads(raw.decode("utf8"))
    with pytest.raises((ValueError, UnicodeError)):
        prompt.loads(raw)


def test_duplicate_truncated_fields_and_canonical_nested_order():
    # Deliberately use reversed insertion order, escaped characters, astral
    # Unicode, and fields with identical first 32 characters.
    value = {"z": ["abc", False, None, 3, 2.4e-5, -0.0, 1 << 128], "a": {"z": "\\", "a": "\b\f\n"}}
    fields = {("key" * 12 + str(i)): i for i in reversed(range(23))}
    items = [{"role": "assistant", "content": value, **fields}, [], {}, True, None, "\udcff",
             {"type": "tool", "parts": [{"text": "\U0001f603" * 65536}, {"value": value}]}] * 2
    assert prompt.digest_items(items) == previous(items)


def test_canonical_hashing_matches_full_encoder_at_every_boundary():
    rng = random.Random(8901)
    text = "".join(chr(i) for i in range(32)) + '"\\\u2028\udfff\U0001f34eTi\u1ebfng Vi\u1ec7t'
    items = []
    for delta in range(-3, 4):
        payload = "x" * (prompt._BLOCK + delta) + text * 500
        items.extend([payload, {"text": payload}, {"nested": [{"parts": [payload, {}]}]}])
    for i in range(280):
        key = "".join(rng.choices(text, k=i % 40))
        items.append({key: [i % 7, rng.random(), {}, {"e": False}], "type": "token"})
    old = previous(items)
    assert len(old[1]) == 256
    assert prompt.digest_items(items) == old
    items[-1]["type"] += "!"
    hashes, meta = prompt.digest_items(items)
    assert hashes[-1] != old[0][-1] and hashes[:-1] == old[0][:-1] and meta == old[1]


def test_dense_and_escaped_unicode_exact_wire_semantics():
    for text in ["\U0001f4e6\u0111" * 75000, "x" * 300000 + "\\\u00e9", "x" * 300000 + "\U0001f440"]:
        doc = {"messages": [{"content": text}], "id": (1 << 200) + 1, "codes": [1e-200, -0.0, False]}
        raw = json.dumps(doc, ensure_ascii=False).encode()
        assert prompt.loads(raw) == doc
        assert prompt.digest_items(prompt.loads(raw)["messages"]) == previous(doc["messages"])
    assert prompt.loads(b"") == {}


@pytest.mark.parametrize("boundary", [4096, 16384, 65536, 262144, 524288])
@pytest.mark.parametrize("slashes", [0, 1, 2, 3, 4])
def test_escape_and_multibyte_split_share_the_standard_decoder(boundary, slashes):
    prefix = b'{"text":"'
    for offset in (-1, 0, 1):
        pad = b"a" * (boundary - len(prefix) - slashes + offset)
        raw = prefix + pad + b"\\" * slashes + "\U0001f9ea".encode() + b"x" * prompt._SPARSE_MIN + b'"}'
        if slashes % 2:
            for parse in (prompt.loads, json.loads):
                with pytest.raises(ValueError):
                    parse(raw)
        else:
            assert prompt.loads(raw) == json.loads(raw)


def test_sparse_decoder_falls_back_before_dense_or_truncated_tail():
    prefix = b'{"content":"' + b"x" * (prompt._SPARSE_MIN * 2)
    tail = ("điện toán " * 20000).encode()
    raw = prefix + tail + b'"}'
    assert prompt._text(raw) == raw.decode("utf8")
    assert prompt.loads(raw) == json.loads(raw)
    with pytest.raises(UnicodeDecodeError):
        prompt.loads(prefix + b"\xf0\x91")


def test_ascii_chunk_fast_path_exhaustive_wire_equivalence():
    for symbol in range(128):
        ch = chr(symbol)
        for offset in (-1, 0, 1):
            value = "a" * (prompt._BLOCK + offset) + ch + "b" * prompt._BLOCK
            encoded = json.encoder.encode_basestring(value).encode("utf-8")
            assert b"".join(prompt._quoted(value)) == encoded
    # Sparse direct text and field digests must include even the last chunk
    # after the metadata window closes.
    items = [{"z": 0, "role": "tool", "content": "text"}] * 256
    items += [{"content": "x" * 65536 + "\x7f\U00010000"}]
    assert prompt.digest_items(items) == previous(items)
