"""One request/reply pull of verified build crystals between explicitly attached stores."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import struct

from .maxwell_demon import _decode
from .sketch_iblt_proof import InvertibleBloomLookupTable

_HEADER = struct.Struct("!4sH32s")
_CELL = struct.Struct("!iQQ")
_MAX_WIRE = 8 * 1024 * 1024


def _index(keys, cells):
    if type(cells) is not int or not 16 <= cells <= 4096 or len(keys) > 16384:
        raise ValueError("inventory exceeds protocol bounds")
    table = InvertibleBloomLookupTable(cells)
    lookup = {}
    for key in keys:
        if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError("invalid work key")
        number = int(key[:16], 16)
        if number in lookup:
            raise ValueError("compact ID collision or duplicate")
        lookup[number] = key
        table.insert(number)
    return table, lookup


def _root(keys):
    h = hashlib.sha256()
    for key in sorted(keys):
        h.update(bytes.fromhex(key))
    return h.digest()


def pull_request(store, *, cells=64):
    keys = store.inventory()
    table, _ = _index(keys, cells)
    body = b"".join(_CELL.pack(*row) for row in zip(table.counts, table.key_sums, table.hash_sums))
    return _HEADER.pack(b"X34I", cells, _root(keys))+body


def pull_reply(store, request):
    if len(request) < _HEADER.size:
        raise ValueError("truncated inventory")
    magic, cells, _ = _HEADER.unpack_from(request)
    if magic != b"X34I" or not 16 <= cells <= 4096 or len(request) != _HEADER.size+cells*_CELL.size:
        raise ValueError("invalid inventory framing")
    keys = store.inventory()
    ours, names = _index(keys, cells)
    theirs = InvertibleBloomLookupTable(cells)
    for i, (count, key, check) in enumerate(_CELL.iter_unpack(request[_HEADER.size:])):
        if not 0 <= count <= 16384:
            raise ValueError("invalid inventory count")
        theirs.counts[i], theirs.key_sums[i], theirs.hash_sums[i] = count, key, check
    diff = ours.subtract(theirs).peel()
    if not diff["ok"]:
        raise ValueError("iblt_capacity")
    offers = []
    size = 0
    for compact in diff["only_in_a"]:
        manifest, blob = store.export(names[compact])
        size += 4*((len(blob)+2)//3)+512
        if size > _MAX_WIRE:
            raise ValueError("reply exceeds byte budget")
        offers.append([manifest, base64.b64encode(blob).decode("ascii")])
    message = dict(schema="crystal.pull.v1", request_sha256=hashlib.sha256(request).hexdigest(),
                   source_root=_root(keys).hex(), only_at_receiver=diff["only_in_b"], offers=offers)
    reply = json.dumps(message, separators=(",", ":")).encode("ascii")
    if len(reply) > _MAX_WIRE:
        raise ValueError("reply exceeds byte budget")
    return reply


def consume_reply(store, request, reply, *, expected_outputs):
    """Verify the snapshot, full-digest set and independently trusted outputs before persistence."""
    if len(reply) > _MAX_WIRE or len(request) < _HEADER.size:
        raise ValueError("bad exchange length")
    magic, cells, original = _HEADER.unpack_from(request)
    message = json.loads(reply)
    if (magic != b"X34I" or message["schema"] != "crystal.pull.v1" or
            message["request_sha256"] != hashlib.sha256(request).hexdigest()):
        raise ValueError("reply to different inventory")
    keys = store.inventory()
    _, lookup = _index(keys, cells)
    if _root(keys) != original:
        raise ValueError("receiver inventory changed; issue a fresh request")
    source_keys = set(keys) - {lookup[i] for i in message["only_at_receiver"]}
    verified = []
    for manifest, encoded in message["offers"]:
        key = manifest["work_sha256"]
        if key in source_keys or key not in expected_outputs or manifest["output_sha256"] != expected_outputs[key]:
            raise ValueError("unexpected crystal")
        blob = base64.b64decode(encoded, validate=True)
        if hashlib.blake2s(blob, digest_size=16).hexdigest() != manifest["object_blake2s"]:
            raise ValueError("corrupt crystal")
        _decode(blob, expected_outputs[key], manifest["bytes"])
        source_keys.add(key)
        verified.append((manifest, blob))
    if _root(source_keys).hex() != message["source_root"]:
        raise ValueError("full inventory mismatch")
    inserted = sum(store.receive(m, blob, expected_work=m["work_sha256"],
                                 expected_output=expected_outputs[m["work_sha256"]]) for m, blob in verified)
    return dict(ok=True, inserted=inserted, request_bytes=len(request), reply_bytes=len(reply))
