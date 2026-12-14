"""Bind a deterministic Roslyn DLL to the source checksums in its portable PDB.

Read only the debug directory and Document table for an eligible leaf. Format:
dotnet/runtime v10.0.0, docs/design/specs/{PE-COFF,PortablePdb-Metadata}.md.
Unsupported emit formats are never accepted as proof of a replay.
"""
from __future__ import annotations

import hashlib
import struct
from pathlib import Path

from .dotnet_graph import InvalidBuild, digest, require


_SHA256_GUID = bytes.fromhex("0fd02988b8111342878b770e8597ac16")
_MAX_FILE = 4 << 20


def _slice(data, offset, size):
    require(0 <= offset <= offset + size <= len(data), "invalid symbol range")
    return data[offset:offset + size]


def _number(data, offset, width=4):
    return int.from_bytes(_slice(data, offset, width), "little")


def _debug_entries(image):
    """Map the PE debug data directory (entry 6) through its section."""
    pe = _number(image, 60)
    require(image[:2] == b"MZ" and _slice(image, pe, 4) == b"PE\0\0", "invalid assembly")
    sections = _number(image, pe + 6, 2)
    header = pe + 24
    length = _number(image, pe + 20, 2)
    magic = _number(image, header, 2)
    require(magic in (0x10B, 0x20B) and 0 < sections <= 96, "invalid PE header")
    directory = 96 if magic == 0x10B else 112
    require(length >= directory + 56 and _number(image, header + directory - 4) >= 7, "no debug data")
    rva, size = struct.unpack_from("<II", image, header + directory + 48)
    require(0 < size <= 28 * 64 and size % 28 == 0, "invalid debug directory")
    for i in range(sections):
        section = header + length + 40 * i
        address, raw_size, offset = struct.unpack_from("<III", image, section + 12)
        if address <= rva and rva + size <= address + raw_size:
            entries = _slice(image, offset + rva - address, size)
            result = {}
            for _, stamp, _, _, kind, count, _, start in struct.iter_unpack("<IIHHIIII", entries):
                if kind in (2, 19):
                    require(kind not in result, "duplicate debug entry")
                    result[kind] = stamp, _slice(image, start, count)
            return result
    raise InvalidBuild("missing debug section")


def _streams(data):
    require(data[:4] == b"BSJB", "not a portable PDB")
    pos = 16 + _number(data, 12)
    count = _number(data, pos + 2, 2)
    require(4 <= count <= 16, "invalid PDB streams")
    pos += 4
    streams = {}
    for _ in range(count):
        start, size = struct.unpack_from("<II", data, pos)
        pos += 8
        stop = data.index(b"\0", pos, pos + 32)
        name = data[pos:stop]
        require(name not in streams and start + size <= len(data), "invalid metadata stream")
        streams[name] = (start, size)
        pos = (stop + 4) & ~3
    return streams


def _compressed(data, start):
    first = data[start]
    if first < 128:
        return first, start + 1
    require(first < 224, "invalid compressed integer")
    width, mask = (2, 0x3FFF) if first < 192 else (4, 0x1FFFFFFF)
    return int.from_bytes(_slice(data, start, width), "big") & mask, start + width


def _blob(heap, position):
    length, start = _compressed(heap, position)
    require(length <= 32768, "symbol blob too large")
    return _slice(heap, start, length)


def _name(heap, index):
    name = _blob(heap, index)
    separator = name[0]
    require(separator in (47, 92), "expected absolute document name")
    parts, cursor, size = [], 1, 0
    while cursor < len(name):
        index, cursor = _compressed(name, cursor)
        part = _blob(heap, index)
        size += len(part) + 1
        require(size <= 32768 and len(parts) < 1024, "invalid document name")
        parts.append(bytes(part).decode("utf-8"))
    return Path(chr(separator).join(parts))


def _documents(tables, blobs, guids, expected):
    # Document (0x30) is the first table in a standalone portable PDB.
    mask = _number(tables, 8, 8)
    require(mask & ((1 << 49) - 1) == 1 << 48, "missing document table")
    count = _number(tables, 24)
    require(0 < count <= 4096, "document count")
    guid = 4 if tables[6] & 2 else 2
    blob = 4 if tables[6] & 4 else 2
    pos = 24 + 4 * mask.bit_count()
    result = {}
    for _ in range(count):
        path = _name(blobs, _number(tables, pos, blob))
        algorithm = _number(tables, pos + blob, guid)
        checksum = _number(tables, pos + blob + guid, blob)
        pos += 2 * (guid + blob)
        if path not in expected:
            continue
        require(path not in result and _slice(guids, 16 * (algorithm - 1), 16) == _SHA256_GUID,
                "invalid document identity")
        value = _blob(blobs, checksum)
        require(len(value) == 32, "invalid source checksum")
        result[path] = value.hex()
    require(result.keys() == expected, "missing source document")
    return result


def _read(path):
    require(path.resolve(strict=True) == path and path.is_file(), "redirected compiler output")
    with path.open("rb") as source:
        data = source.read(_MAX_FILE + 1)
    require(len(data) <= _MAX_FILE, "symbol validation size limit")
    return data


def attest(repo, project, product, dll):
    """Return hashes of the *same bytes* that must reach every test directory."""
    image = _read(dll)
    symbols = _read(dll.with_suffix(".pdb"))
    try:
        entries = _debug_entries(image)
        stamp, codeview = entries[2]
        _, checksum = entries[19]
        streams = _streams(symbols)
        start, size = streams[b"#Pdb"]
        require(size >= 20 and codeview[:4] == b"RSDS"
                and codeview[4:20] + stamp.to_bytes(4, "little") == symbols[start:start + 20],
                "DLL and PDB identity mismatch")
        raw = memoryview(symbols)
        content = hashlib.sha256(raw[:start])
        content.update(bytes(20))
        content.update(raw[start + 20:])
        require(checksum == b"SHA256\0" + content.digest(), "PDB checksum mismatch")
        docs = _documents(*(_slice(raw, *streams[k]) for k in (b"#~", b"#Blob", b"#GUID")),
                          project.sources | dict(product.generated).keys())
        actual = digest(sorted((p.relative_to(repo).as_posix(), docs[p]) for p in project.sources))
        require(actual == project.content and all(docs[p] == value for p, value in product.generated),
                "compiled source mismatch")
    except InvalidBuild:
        raise
    except (ValueError, IndexError, KeyError, struct.error) as exc:
        raise InvalidBuild("invalid portable PDB") from exc
    return {dll.name: hashlib.sha256(image).hexdigest(),
            dll.with_suffix(".pdb").name: hashlib.sha256(symbols).hexdigest()}
