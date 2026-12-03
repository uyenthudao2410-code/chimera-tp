"""Compile a frozen, readable context prefix and an append-only tail of line/multi-hunk edits."""

from __future__ import annotations

import base64
import json

from .coprime_kv_swarm import CanonicalKvPrefixCompiler
from .tala_delta import MAX_OBJECT, _MH_INLINE, _MH_REF, unpack, unpack_hunks, unpack_kind


def canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    ).encode("utf-8")


def scope(kind, session):
    if not isinstance(session, str) or not 1 <= len(session.encode()) <= 320:
        raise ValueError("invalid session name")
    return canonical([kind, session]).decode()


def _line_number(raw: bytes, byte_offset: int) -> int:
    return raw[:byte_offset].count(b"\n") + 1


class SessionSpine:
    def __init__(self, rom, session):
        self.rom = rom
        self.stream = scope("spine", session)

    def freeze(self, blocks):
        if not isinstance(blocks, list) or not 1 <= len(blocks) <= 1024:
            raise ValueError("expected 1..1024 base blocks")
        if any(
            not isinstance(b, dict)
            or type(b.get("layer")) is not int
            or b["layer"] not in (0, 1, 2)
            or not isinstance(b.get("key"), str)
            or not b["key"]
            or not isinstance(b.get("content"), str)
            for b in blocks
        ):
            raise ValueError("each base block needs a layer 0..2, key and text")
        if len({b["key"] for b in blocks}) != len(blocks):
            raise ValueError("keys must be unique within a session")
        if sum(len(b["content"].encode()) for b in blocks) > MAX_OBJECT:
            raise ValueError("base prefix exceeds 4 MiB")
        ordered = CanonicalKvPrefixCompiler().compile_request(self.stream, blocks)["blocks"]
        manifest = [[b.layer, b.key] for b in ordered]
        items = [("b:" + b.key, b.content.encode()) for b in ordered]
        items.append(("@prefix", canonical(manifest)))
        pins = self.rom.pin_many(self.stream, items)
        return {"prefix_manifest": pins.pop("@prefix"), "anchors": {k[2:]: v for k, v in pins.items()}}

    def update(self, key, generation, text):
        return self.rom.append(self.stream, "b:" + key, generation, text.encode())

    def messages(self):
        manifest = json.loads(self.rom.get(self.rom.anchor(self.stream, "@prefix")))
        base_bytes_by_key: dict[str, bytes] = {}
        for layer, key in manifest:
            sha = self.rom.anchor(self.stream, "b:" + key)
            raw = self.rom.get(sha)
            base_bytes_by_key[key] = raw
            yield dict(type="base", layer=layer, key=key, sha256=sha, text=raw.decode())
        for name, _, packet in self.rom.events(self.stream):
            key = name[2:]
            kind = unpack_kind(packet)
            seq, anchor, target, start, removed, size, referenced, body = unpack(packet)
            base_raw = base_bytes_by_key.get(key)
            if kind in (_MH_INLINE, _MH_REF):
                blob = self.rom.get(body.hex()) if referenced else body
                hunks_raw = unpack_hunks(blob, start)
                hunks = []
                for h_start, h_rem, h_ins in hunks_raw:
                    item = dict(
                        line_start=_line_number(base_raw, h_start) if base_raw is not None else None,
                        byte_offset=h_start,
                        remove_bytes=h_rem,
                        removed_lines=(
                            base_raw[h_start : h_start + h_rem].count(b"\n")
                            if base_raw is not None
                            else None
                        ),
                    )
                    try:
                        item["insert"] = h_ins.decode()
                    except UnicodeDecodeError:
                        item["insert_base64"] = base64.b64encode(h_ins).decode("ascii")
                    hunks.append(item)
                entry = dict(
                    type="stage",
                    format="multi_hunk",
                    key=key,
                    seq=seq,
                    base=anchor,
                    result=target,
                    hunk_count=start,
                    remove_bytes=removed,
                    payload_bytes=size,
                    hunks=hunks,
                )
                if referenced:
                    entry["object_sha256"] = body.hex()
                yield entry
                continue

            entry = dict(
                type="stage",
                key=key,
                seq=seq,
                base=anchor,
                result=target,
                byte_offset=start,
                remove_bytes=removed,
                insert_bytes=size,
            )
            if base_raw is not None:
                entry["line_start"] = _line_number(base_raw, start)
            if referenced:
                entry["object_sha256"] = body.hex()
            else:
                try:
                    entry["insert"] = body.decode()
                except UnicodeDecodeError:
                    entry["insert_base64"] = base64.b64encode(body).decode("ascii")
            yield entry
