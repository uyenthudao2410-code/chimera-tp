"""Serialize verified stage handoffs on any authenticated byte transport."""

from __future__ import annotations

import base64
import binascii

from . import crystal_exchange, tala_delta
from .tala_spine import canonical


def encode(raw):
    return base64.b64encode(raw).decode("ascii")


def decode(encoded, limit):
    if not isinstance(encoded, str) or len(encoded) > (limit + 2) // 3 * 4:
        raise ValueError("encoded object exceeds transport bound")
    try:
        value = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("invalid base64 object") from exc
    if len(value) > limit:
        raise ValueError("decoded object exceeds transport bound")
    return value


def offer(rom, stream, name, generation, *, include_spill=True):
    row = rom.db.execute("SELECT packet FROM stages WHERE stream=? AND name=? AND seq=?",
                         (stream, name, generation)).fetchone()
    if not row:
        raise KeyError("unknown stage")
    packet = row[0]
    seq, base, target, _, _, _, referenced, body = tala_delta.unpack(packet)
    contents = {"schema": "chimera.tala.stage.v1", "packet": encode(packet)}
    if referenced and include_spill:
        contents["spill"] = encode(rom.get(body.hex()))
    return dict(wire=contents, manifest=dict(generation=seq, anchor=base, target=target),
                frame_bytes=len(packet), message_bytes=len(canonical(contents)))


def accept(rom, stream, name, wire, manifest, *, checkpoint=False):
    if (not isinstance(wire, dict) or wire.get("schema") != "chimera.tala.stage.v1"
            or set(wire) - {"schema", "packet", "spill"}):
        raise ValueError("invalid stage envelope")
    packet = decode(wire["packet"], tala_delta.MAX_FRAME)
    seq, base, result, *_ = tala_delta.unpack(packet)
    if (manifest.get("generation") != seq or manifest.get("anchor") != base
            or manifest.get("target") != result):
        raise ValueError("handoff does not match the receiver's trusted manifest")
    spill = decode(wire["spill"], tala_delta.MAX_OBJECT) if "spill" in wire else None
    content = rom.accept(stream, name, packet, generation=seq, expected=result, bind_anchor=base,
                         spill=spill, checkpoint=checkpoint)
    return dict(sha256=tala_delta.digest(content), bytes=len(content), generation=seq)


def reconcile(source, destination, trusted, *, cells=16):
    request = crystal_exchange.pull_request(destination, cells=cells)
    reply = crystal_exchange.pull_reply(source, request)
    return crystal_exchange.consume_reply(destination, request, reply, expected_outputs=trusted)


def serve(rom, message):
    """Receiver-side protocol. Its caller authenticates the session and manifest."""
    op = message["op"]
    if op == "inventory":
        return {"request": encode(crystal_exchange.pull_request(rom, cells=message.get("cells", 16)))}
    if op == "sync":
        return crystal_exchange.consume_reply(
            rom, decode(message["request"], 1 << 17), decode(message["reply"], crystal_exchange._MAX_WIRE),
            expected_outputs=message["trusted"])
    if op == "stage":
        return accept(rom, message["stream"], message["name"], message["wire"], message["manifest"],
                      checkpoint=message.get("checkpoint") is True)
    raise ValueError("unknown exchange operation")
